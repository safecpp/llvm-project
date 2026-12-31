#!/usr/bin/env python3
"""List the unsafe regions of a code base, for review.

Compiles every C++ file of a compilation database with the Safe C++ compiler,
which writes where each file's unsafe regions are (-fsafecxx-port-report),
and lists them: every 'unsafe' block, condition, mem-initializer and match
arm, with the function it is in and the reason given for it. The reason is
the comment that starts 'SAFETY:' on the lines immediately above the region.
A region with no such comment is marked.

Usage: safecxx_unsafe_audit.py [-p BUILD_DIR] [options] [FILE...]
       safecxx_unsafe_audit.py --reports REPORT.json... [options]

What is inside an unsafe region is code the compiler doesn't check. The list
says where that code is and what was claimed for it, not whether the claim
is true.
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
# Options that name an output or a dependency file, with the number of
# arguments after each that go with it.
DROPPED = {"-o": 1, "-MF": 1, "-MT": 1, "-MQ": 1, "-c": 0, "-MD": 0, "-MMD": 0,
           "-MP": 0, "-MG": 0, "-M": 0, "-MM": 0}
POINTER_KINDS = ("pointer dereference", "pointer arithmetic", "pointer difference",
                 "pointer comparison")
CALL_KINDS = ("call", "constructor call", "destructor call", "call that destroys")
# What a region can be needed for, in the order the summary lists them.
CAUSES = ("raw pointer", "legacy reference", "call into the project", "call outside the project",
          "other")
LINE_COMMENT = re.compile(r"^\s*//+!?<?\s?(.*)$")
SAFETY = re.compile(r"^SAFETY\s*:\s*(.*)$", re.IGNORECASE | re.DOTALL)


def fail(message):
    sys.exit("safecxx_unsafe_audit: " + message)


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
    fail("no Safe C++ compiler found; pass --clang or set SAFECXX_BIN to the bin directory "
         "of one")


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
                            capture_output=True, text=True, errors="replace")
    try:
        with open(report, encoding="utf-8") as f:
            return entry, json.load(f), []
    except (OSError, ValueError):
        return entry, None, result.stderr.strip().splitlines()[-1:] or ["no report written"]


class Sources:
    """The lines of the files the regions are in, read once each."""

    def __init__(self):
        self.files = {}

    def lines(self, path):
        if path not in self.files:
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    self.files[path] = f.read().splitlines()
            except OSError:
                self.files[path] = []
        return self.files[path]

    def comment_above(self, path, line):
        """The text of the comment on the lines immediately above a line.

        Line comments, or one block comment that ends on the line above. A
        blank line ends it.
        """
        lines = self.lines(path)
        at = line - 2
        if at < 0 or at >= len(lines):
            return ""
        if lines[at].rstrip().endswith("*/") and not LINE_COMMENT.match(lines[at]):
            block = []
            while at >= 0:
                block.insert(0, lines[at])
                if "/*" in lines[at]:
                    break
                at -= 1
            text = "\n".join(block)
            text = text[text.index("/*") + 2:text.rindex("*/")] if "/*" in text else ""
            return "\n".join(part.strip().lstrip("*").strip() for part in text.splitlines()).strip()
        found = []
        while at >= 0:
            match = LINE_COMMENT.match(lines[at])
            if not match:
                break
            found.insert(0, match.group(1).rstrip())
            at -= 1
        return "\n".join(found).strip()

    def reason(self, path, line):
        """What a 'SAFETY:' comment above the line says, or None without one."""
        comment = self.comment_above(path, line)
        parts = comment.splitlines()
        for i, part in enumerate(parts):
            match = SAFETY.match(part.strip())
            if match:
                return " ".join([match.group(1).strip()] + [p.strip() for p in parts[i + 1:]]).strip()
        return None

    def text(self, path, line):
        lines = self.lines(path)
        return lines[line - 1].strip() if 0 < line <= len(lines) else ""


def describe(operations, directory, root):
    """What a region's operations are, and the causes and callees among them."""
    holds, causes, callees = [], set(), set()
    for op in operations:
        kind, callee = op["kind"], op.get("callee")
        text = kind
        if kind in POINTER_KINDS:
            causes.add("raw pointer")
        elif kind == "legacy reference":
            causes.add("legacy reference")
        elif kind in CALL_KINDS and callee:
            where = op.get("callee_location") or ""
            file = os.path.normpath(os.path.join(directory, where.rsplit(":", 2)[0])) if where else ""
            own = bool(file) and os.path.commonpath([root, file]) == root
            causes.add("call into the project" if own else "call outside the project")
            callees.add((callee, own))
            text = f"{kind} of {callee}" if kind != "call" else f"call to {callee}"
        else:
            causes.add("other")
        if text not in holds:
            holds.append(text)
    return holds, sorted(causes, key=CAUSES.index), sorted(callees)


def collect(reports, root, sources):
    """The unsafe regions under root, each once, from (report, directory) pairs."""
    regions = {}
    for report, directory in reports:
        for fn in report.get("functions", []):
            for region in fn.get("unsafe_regions", []):
                if not region.get("location"):
                    continue
                name, line, column = region["location"].rsplit(":", 2)
                file = os.path.normpath(os.path.join(directory, name))
                line, column = int(line), int(column)
                if os.path.commonpath([root, file]) != root:
                    continue
                key = (file, line, column, region["kind"])
                if key in regions:
                    continue
                reason = sources.reason(file, line)
                operations = region.get("operations")
                holds, causes, callees = describe(operations or [], directory, root)
                regions[key] = {
                    "file": os.path.relpath(file, root), "line": line, "column": column,
                    "kind": region["kind"], "lines": region["lines"],
                    "function": fn["name"], "safe_function": bool(fn.get("safe")),
                    "reason": reason, "documented": bool(reason),
                    "code": sources.text(file, line),
                    # None for a region in a template, which isn't searched.
                    "holds": holds if operations is not None else None,
                    "causes": causes,
                    "callees": [{"name": name, "in_project": own} for name, own in callees],
                }
    return sorted(regions.values(), key=lambda r: (r["file"], r["line"], r["column"]))


def print_list(regions, summary, root, missing_only, out):
    print(f"Unsafe regions under {root}\n", file=out)
    shown = [r for r in regions if not (missing_only and r["documented"])]
    file = None
    for r in shown:
        if r["file"] != file:
            file = r["file"]
            print(file, file=out)
        size = "" if r["lines"] <= 1 else f", {r['lines']} lines"
        print(f"  {r['line']:>5}  {r['kind']}{size}, in {r['function']}", file=out)
        print(f"         {r['code']}", file=out)
        if r["holds"] is None:
            print("         in a template, so what it holds wasn't looked for", file=out)
        elif not r["holds"]:
            print("         holds nothing that needs it", file=out)
        else:
            more = f"; and {len(r['holds']) - 4} more" if len(r["holds"]) > 4 else ""
            print(f"         holds: {'; '.join(r['holds'][:4])}{more}", file=out)
        if r["documented"]:
            print(f"         SAFETY: {r['reason']}", file=out)
        else:
            print("         no SAFETY comment", file=out)
    if shown:
        print(file=out)
    total = summary["regions"]
    print(f"  unsafe regions            {total:>6}   ({summary['lines']} lines)", file=out)
    for kind, count in summary["by_kind"].items():
        print(f"    {kind:<23} {count:>6}", file=out)
    share = f"{100.0 * summary['documented'] / total:.1f}%" if total else "-"
    print(f"  with a SAFETY comment     {summary['documented']:>6}   {share}", file=out)
    print(f"  without one               {summary['undocumented']:>6}", file=out)
    print("\n  what the regions are needed for           regions   only that", file=out)
    for cause, counts in summary["causes"].items():
        print(f"    {cause:<38} {counts['regions']:>8} {counts['only']:>10}", file=out)
    if summary["unneeded"]:
        print(f"    {'nothing: the unsafe can go':<38} {summary['unneeded']:>8}", file=out)
    if summary["not_searched"]:
        print(f"    {'not looked for (in a template)':<38} {summary['not_searched']:>8}", file=out)
    for title, key in (("functions of the project that aren't safe, by the regions that call them",
                        "project_callees"),
                       ("functions outside the project, by the regions that call them",
                        "external_callees")):
        if summary[key]:
            print(f"\n  {title}", file=out)
            for name, count in summary[key]:
                print(f"    {count:>5}  {name}", file=out)
    if summary["files"]:
        print("\n  files with the most regions without a SAFETY comment", file=out)
        for name, count in summary["files"]:
            print(f"    {count:>5}  {name}", file=out)
    if summary["failed"]:
        print(f"\n  not listed, because they didn't compile: {len(summary['failed'])} files",
              file=out)
        for item in summary["failed"][:10]:
            print(f"    {item['file']}: {item['error']}", file=out)
    print("\nThe list says where the unchecked code is and what was claimed for it, not whether\n"
          "the claim is true.", file=out)


def write_markdown(regions, summary, root, path):
    """A checklist for a review, one box for each region."""
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# Unsafe regions of {os.path.basename(root)}\n\n")
        f.write(f"{summary['regions']} regions, {summary['documented']} with a `SAFETY:` "
                f"comment and {summary['undocumented']} without.\n")
        file = None
        for r in regions:
            if r["file"] != file:
                file = r["file"]
                f.write(f"\n## {file}\n\n")
            reason = r["reason"] if r["documented"] else "**no SAFETY comment**"
            f.write(f"- [ ] line {r['line']}, {r['kind']} in `{r['function']}`: {reason}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="*", help="only these files of the database")
    parser.add_argument("-p", dest="build", default=".",
                        help="directory with compile_commands.json (default: .)")
    parser.add_argument("--reports", nargs="+", metavar="REPORT",
                        help="list from reports already written, instead of compiling")
    parser.add_argument("--clang", help="the Safe C++ compiler (default: $SAFECXX_BIN/clang++, "
                        "then clang++ on PATH)")
    parser.add_argument("--root", default=".", help="list only code under this directory "
                        "(default: the current directory)")
    parser.add_argument("--missing", action="store_true",
                        help="list only the regions without a SAFETY comment")
    parser.add_argument("--summary", action="store_true", help="print the counts only")
    parser.add_argument("--top", type=int, default=10, metavar="N",
                        help="list the N functions that the most regions call")
    parser.add_argument("--json", metavar="FILE", help="also write the list as JSON")
    parser.add_argument("--markdown", metavar="FILE",
                        help="also write the list as a checklist for a review")
    parser.add_argument("--fail-undocumented", action="store_true",
                        help="exit with status 1 if a region has no SAFETY comment")
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1)
    args = parser.parse_args()
    root = os.path.realpath(args.root)

    reports, failed = [], []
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
            fail(f"{e}; pass -p with the directory of compile_commands.json")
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
            fail(f"no C++ files under {root} in {database}")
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
                        reports.append((report, entry["directory"]))

    regions = collect(reports, root, Sources())
    undocumented = collections.Counter(r["file"] for r in regions if not r["documented"])
    causes = {cause: {"regions": 0, "only": 0} for cause in CAUSES}
    project, external = collections.Counter(), collections.Counter()
    for r in regions:
        for cause in r["causes"]:
            causes[cause]["regions"] += 1
            causes[cause]["only"] += len(r["causes"]) == 1
        for callee in r["callees"]:
            (project if callee["in_project"] else external)[callee["name"]] += 1
    summary = {
        "regions": len(regions),
        "lines": sum(r["lines"] for r in regions),
        "by_kind": dict(collections.Counter(r["kind"] for r in regions).most_common()),
        "documented": sum(r["documented"] for r in regions),
        "undocumented": sum(not r["documented"] for r in regions),
        "causes": {cause: counts for cause, counts in causes.items() if counts["regions"]},
        "unneeded": sum(r["holds"] == [] for r in regions),
        "not_searched": sum(r["holds"] is None for r in regions),
        "project_callees": project.most_common(max(0, args.top)),
        "external_callees": external.most_common(max(0, args.top)),
        "files": undocumented.most_common(10),
        "failed": sorted(failed, key=lambda item: item["file"]),
    }
    print_list([] if args.summary else regions, summary, root, args.missing, sys.stdout)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"root": root, "summary": summary, "regions": regions}, f, indent=2)
            f.write("\n")
    if args.markdown:
        write_markdown(regions, summary, root, args.markdown)
    if args.fail_undocumented and summary["undocumented"]:
        print(f"\nsafecxx_unsafe_audit: {summary['undocumented']} unsafe regions have no SAFETY "
              "comment", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
