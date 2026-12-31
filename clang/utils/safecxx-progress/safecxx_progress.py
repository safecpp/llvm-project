#!/usr/bin/env python3
"""How much of a code base is Safe C++.

Compiles every C++ file of a compilation database with the Safe C++ compiler,
which writes what it found in each (-fsafecxx-port-report), and adds the
reports up: how many functions are 'safe', how many are in code with the
safety feature but not yet safe, how many are in code without it, and how
much of the safe code is inside 'unsafe' blocks.

Usage: safecxx_progress.py [-p BUILD_DIR] [options] [FILE...]
       safecxx_progress.py --reports REPORT.json... [options]

The numbers measure conversion, not safety. What is in an 'unsafe' block is
not checked whatever the share of safe functions, and the compiler is
experimental.
"""

import argparse
import collections
import concurrent.futures
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

CXX_SUFFIXES = (".cpp", ".cc", ".cxx", ".c++", ".C", ".cppm", ".ixx")
FEATURE_LINE = re.compile(r"^[ \t]*#[ \t]*feature[ \t]+on[ \t]+safety\b", re.MULTILINE)
# Options that name an output or a dependency file, with the number of
# arguments after each that go with it.
DROPPED = {"-o": 1, "-MF": 1, "-MT": 1, "-MQ": 1, "-c": 0, "-MD": 0, "-MMD": 0,
           "-MP": 0, "-MG": 0, "-M": 0, "-MM": 0}

UNCHECKED, UNSAFE, SAFE = "feature off", "feature on, not safe", "safe"


def find_compiler(given):
    """The Safe C++ compiler: --clang, $SAFECXX_BIN, the package the script is in, or PATH."""
    candidates = [given] if given else []
    if os.environ.get("SAFECXX_BIN"):
        candidates.append(os.path.join(os.environ["SAFECXX_BIN"], "clang++"))
    # In a release package the scripts are in share/safecxx/<name>, three
    # directories below the one that holds bin.
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..",
                                   "bin", "clang++"))
    candidates.append("clang++")
    for candidate in candidates:
        try:
            out = subprocess.run([candidate, "-dM", "-E", "-x", "c++", os.devnull],
                                 capture_output=True, text=True).stdout
        except OSError:
            continue
        if "__SAFE_CXX__" in out:
            # Each file is compiled in its own directory, so the path is made
            # absolute here.
            return os.path.abspath(shutil.which(candidate) or candidate)
    sys.exit("safecxx_progress: no Safe C++ compiler found; pass --clang or set SAFECXX_BIN "
             "to the bin directory of one")


def report_command(entry, compiler, report):
    """The entry's command, changed to check the file and write the report."""
    args = entry.get("arguments") or shlex.split(entry["command"])
    out = [compiler]
    skip = 0
    for arg in args[1:]:
        if skip:
            skip -= 1
        elif arg in DROPPED:
            skip = DROPPED[arg]
        elif arg.startswith(("-MF", "-MT", "-MQ")) or (arg.startswith("-o") and len(arg) > 2):
            pass
        else:
            out.append(arg)
    # No error limit: at the limit the compiler stops looking at the rest of
    # the file, and a file being migrated can have more errors than that.
    return out + ["-fsyntax-only", "-w", "-ferror-limit=0", "-Xclang",
                  "-fsafecxx-port-report=" + report]


def run_entry(job):
    entry, compiler, report = job
    result = subprocess.run(report_command(entry, compiler, report), cwd=entry["directory"],
                            capture_output=True, text=True)
    if not os.path.exists(report):
        return entry, None, result.stderr.strip().splitlines()[-1:] or ["no report written"]
    try:
        with open(report, encoding="utf-8") as f:
            return entry, json.load(f), []
    except ValueError:
        # The compiler stopped while it was writing the report.
        crashed = [line for line in result.stderr.splitlines()
                   if "Assertion" in line or "PLEASE submit a bug report" in line]
        return entry, None, (crashed[:1] or result.stderr.strip().splitlines()[-1:]
                             or [f"the compiler ended with status {result.returncode} and left "
                                 "the report unfinished"])


def resolve(location, directory):
    """'file:line:col' as (absolute file, line, column)."""
    name, line, column = location.rsplit(":", 2)
    return os.path.normpath(os.path.join(directory, name)), int(line), int(column)


class Totals:
    def __init__(self):
        self.functions = collections.Counter()
        self.lines = collections.Counter()
        self.unsafe_blocks = 0
        self.unsafe_lines = 0
        self.unsafe_lines_in_safe = 0
        self.portable = 0

    def add(self, fn):
        self.functions[fn["state"]] += 1
        self.lines[fn["state"]] += fn["lines"]
        self.unsafe_blocks += fn["unsafe_blocks"]
        self.unsafe_lines += fn["unsafe_lines"]
        if fn["state"] == SAFE:
            self.unsafe_lines_in_safe += fn["unsafe_lines"]
            self.portable += fn["portable"]

    def as_dict(self):
        total = sum(self.functions.values())
        total_lines = sum(self.lines.values())
        return {
            "functions": {"total": total, "safe": self.functions[SAFE],
                          "feature_on_not_safe": self.functions[UNSAFE],
                          "feature_off": self.functions[UNCHECKED]},
            "lines": {"total": total_lines, "safe": self.lines[SAFE],
                      "feature_on_not_safe": self.lines[UNSAFE],
                      "feature_off": self.lines[UNCHECKED],
                      "checked": self.lines[SAFE] - self.unsafe_lines_in_safe},
            "unsafe_blocks": self.unsafe_blocks,
            "unsafe_lines": self.unsafe_lines,
            "safe_functions_portable_to_rust": self.portable,
            "safe_function_share": round(100.0 * self.functions[SAFE] / total, 1) if total else 0.0,
            "checked_line_share":
                round(100.0 * (self.lines[SAFE] - self.unsafe_lines_in_safe) / total_lines, 1)
                if total_lines else 0.0,
        }


def collect(reports, root):
    """The functions defined under root, each once, from (report, directory) pairs."""
    functions = {}
    reasons = collections.Counter()
    for report, directory in reports:
        listed = [(fn, None) for fn in report.get("unchecked_functions", [])]
        listed += [(fn, fn) for fn in report.get("functions", []) if fn.get("defined")
                   and "lines" in fn]
        for fn, checked in listed:
            if not fn.get("location"):
                continue
            file, line, column = resolve(fn["location"], directory)
            if os.path.commonpath([root, file]) != root:
                continue
            key = (file, line, column, fn["name"])
            if key in functions:
                continue
            state = UNCHECKED if checked is None else SAFE if fn["safe"] else UNSAFE
            functions[key] = {
                "name": fn["name"], "file": file, "line": line, "state": state,
                "lines": fn["lines"],
                "unsafe_blocks": fn.get("unsafe_blocks", 0),
                "unsafe_lines": fn.get("unsafe_lines", 0),
                "portable": bool(checked and fn.get("portable")),
            }
            if state == SAFE:
                for reason in {r["kind"] for r in fn.get("reasons", [])}:
                    reasons[reason] += 1
    return list(functions.values()), reasons


def has_feature(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return bool(FEATURE_LINE.search(f.read()))
    except OSError:
        return False


def share(part, whole):
    return f"{100.0 * part / whole:5.1f}%" if whole else "    -"


def print_summary(summary, root, out):
    t, f, l = summary["total"], summary["total"]["functions"], summary["total"]["lines"]
    files = summary["files"]
    print(f"Safe C++ progress for {root}\n", file=out)
    print(f"  files with '#feature on safety'   {files['feature_on']:>7} of {files['total']}",
          file=out)
    print(f"\n  functions                         {'count':>7} {'share':>6} {'lines':>8} {'share':>6}",
          file=out)
    for label, key in (("safe", "safe"), ("feature on, not yet safe", "feature_on_not_safe"),
                       ("feature off", "feature_off")):
        print(f"    {label:<31} {f[key]:>7} {share(f[key], f['total'])} {l[key]:>8} "
              f"{share(l[key], l['total'])}", file=out)
    print(f"    {'all':<31} {f['total']:>7} {'':>6} {l['total']:>8}", file=out)
    print(f"\n  unsafe blocks                     {t['unsafe_blocks']:>7}   "
          f"({t['unsafe_lines']} lines)", file=out)
    print(f"  lines the compiler checks         {l['checked']:>7} {share(l['checked'], l['total'])}"
          "   (safe functions, less their unsafe blocks)", file=out)
    print(f"  safe functions portable to Rust   {t['safe_functions_portable_to_rust']:>7} "
          f"of {f['safe']}", file=out)
    if summary["not_portable_reasons"]:
        print("    not portable because of: " + ", ".join(
            f"{kind} ({count})" for kind, count in summary["not_portable_reasons"].items()),
            file=out)
    if summary["directories"]:
        print(f"\n  by directory                      {'safe':>7} {'of':>6} {'share':>6}", file=out)
        for name, d in summary["directories"].items():
            df = d["functions"]
            print(f"    {name:<31} {df['safe']:>7} {df['total']:>6} {share(df['safe'], df['total'])}",
                  file=out)
    if summary["largest_not_safe"]:
        print("\n  largest functions not yet safe", file=out)
        for fn in summary["largest_not_safe"]:
            print(f"    {fn['lines']:>5} lines  {fn['name']}  ({fn['file']}:{fn['line']}, "
                  f"{fn['state']})", file=out)
    if summary["failed"]:
        print(f"\n  not counted, because they didn't compile: {len(summary['failed'])} files",
              file=out)
        for item in summary["failed"][:10]:
            print(f"    {item['file']}: {item['error']}", file=out)
    print("\nThese numbers measure conversion, not safety: what is inside an 'unsafe' block is\n"
          "not checked, and the compiler is experimental.", file=out)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="*", help="only these files of the database")
    parser.add_argument("-p", dest="build", default=".",
                        help="directory with compile_commands.json (default: .)")
    parser.add_argument("--reports", nargs="+", metavar="REPORT",
                        help="add up reports already written, instead of compiling")
    parser.add_argument("--clang", help="the Safe C++ compiler (default: $SAFECXX_BIN/clang++, "
                        "then clang++ on PATH)")
    parser.add_argument("--root", default=".", help="count only code under this directory "
                        "(default: the current directory)")
    parser.add_argument("--by-dir", type=int, default=1, metavar="DEPTH",
                        help="break the numbers down by directory to this depth; 0 for none")
    parser.add_argument("--top", type=int, default=10, metavar="N",
                        help="list the N largest functions that aren't safe")
    parser.add_argument("--json", metavar="FILE", help="also write the numbers as JSON")
    parser.add_argument("--fail-under", type=float, metavar="PERCENT",
                        help="exit with status 1 if the share of safe functions is below this")
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1)
    args = parser.parse_args()
    root = os.path.realpath(args.root)

    reports, failed, sources = [], [], set()
    if args.reports:
        # A report names files as the compiler was given them, so relative
        # names are taken from the current directory.
        for path in args.reports:
            with open(path, encoding="utf-8") as f:
                reports.append((json.load(f), os.getcwd()))
    else:
        database = os.path.join(args.build, "compile_commands.json")
        try:
            with open(database, encoding="utf-8") as f:
                entries = json.load(f)
        except OSError as e:
            sys.exit(f"safecxx_progress: {e}; pass -p with the directory of compile_commands.json")
        wanted = {os.path.realpath(f) for f in args.files}
        chosen, seen = [], set()
        for entry in entries:
            file = os.path.realpath(os.path.join(entry["directory"], entry["file"]))
            if file in seen or not file.endswith(CXX_SUFFIXES):
                continue
            if wanted and file not in wanted:
                continue
            if not wanted and os.path.commonpath([root, file]) != root:
                continue
            seen.add(file)
            chosen.append(entry)
        if not chosen:
            sys.exit(f"safecxx_progress: no C++ files under {root} in {database}")
        compiler = find_compiler(args.clang)
        with tempfile.TemporaryDirectory() as work:
            jobs = [(entry, compiler, os.path.join(work, f"{i}.json"))
                    for i, entry in enumerate(chosen)]
            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
                for entry, report, error in pool.map(run_entry, jobs):
                    file = os.path.realpath(os.path.join(entry["directory"], entry["file"]))
                    if report is None:
                        failed.append({"file": os.path.relpath(file, root), "error": " ".join(error)})
                    else:
                        sources.add(file)
                        reports.append((report, entry["directory"]))

    functions, reasons = collect(reports, root)
    total = Totals()
    directories = collections.defaultdict(Totals)
    for fn in functions:
        total.add(fn)
        sources.add(fn["file"])
        if args.by_dir > 0:
            parts = os.path.relpath(os.path.dirname(fn["file"]), root).split(os.sep)
            directories["/".join(parts[:args.by_dir])].add(fn)
    sources = {f for f in sources if os.path.commonpath([root, f]) == root}
    not_safe = sorted((fn for fn in functions if fn["state"] != SAFE),
                      key=lambda fn: (-fn["lines"], fn["file"], fn["line"]))[:max(0, args.top)]
    summary = {
        "root": root,
        "files": {"total": len(sources), "feature_on": sum(map(has_feature, sources))},
        "total": total.as_dict(),
        "not_portable_reasons": dict(reasons.most_common()),
        "directories": {name: directories[name].as_dict() for name in sorted(directories)},
        "largest_not_safe": [{"name": fn["name"], "file": os.path.relpath(fn["file"], root),
                              "line": fn["line"], "lines": fn["lines"], "state": fn["state"]}
                             for fn in not_safe],
        "failed": sorted(failed, key=lambda item: item["file"]),
    }
    print_summary(summary, root, sys.stdout)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)
            f.write("\n")
    below = (args.fail_under is not None
             and summary["total"]["safe_function_share"] < args.fail_under)
    if below:
        print(f"\nsafecxx_progress: {summary['total']['safe_function_share']}% of the functions are "
              f"safe, below the {args.fail_under}% asked for", file=sys.stderr)
    return 1 if below else 0


if __name__ == "__main__":
    sys.exit(main())
