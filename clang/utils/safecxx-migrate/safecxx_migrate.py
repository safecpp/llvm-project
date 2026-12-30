#!/usr/bin/env python3
"""Apply every automatic Safe C++ fix to a code base.

Runs the migration stages over the files of a compilation database, each
until a pass changes nothing:

  1. safecxx-param-to-borrow with the compiler's fix-its: reference and
     pointer parameters become borrows, and call sites follow.
  2. safecxx-mark-safe, once: every function in safety code is marked 'safe'.
  3. The compiler's fix-its for what stage 2 exposed.

Then it compiles each file and lists the errors that are left for a person.

Usage: safecxx_migrate.py [-p BUILD_DIR] [options] [FILE...]
       safecxx_migrate.py [options] FILE... -- COMPILER_FLAGS

The files are rewritten in place. Run it on a tree whose changes are
committed, and read the diff afterwards: the fixes keep what the program
does, but some make a choice a person may want to change.
"""

import argparse
import collections
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

CXX_SUFFIXES = (".cpp", ".cc", ".cxx", ".c++", ".C", ".cppm", ".ixx")
FEATURE_LINE = re.compile(r"^[ \t]*#[ \t]*feature[ \t]+on[ \t]+safety\b", re.MULTILINE)
DIRECTIVE = re.compile(r"^[ \t]*#[ \t]*(\w+)")
APPLIED = re.compile(r"clang-tidy applied (\d+) of (\d+) suggested fixes")
ERROR_LINE = re.compile(r"^(.*?):(\d+):(\d+): (?:fatal )?error: (.*)$")
QUOTED = re.compile(r"'[^']*'")
# Options that name an output or a dependency file, with the number of
# arguments after each that go with it.
DROPPED = {"-o": 1, "-MF": 1, "-MT": 1, "-MQ": 1, "-c": 0, "-MD": 0, "-MMD": 0,
           "-MP": 0, "-MG": 0, "-M": 0, "-MM": 0}
BORROW = "safecxx-param-to-borrow"
MARK = "safecxx-mark-safe"


def fail(message):
    sys.exit("safecxx_migrate: " + message)


def find_tidy(given):
    """clang-tidy with the Safe C++ checks: --clang-tidy, $SAFECXX_BIN, or PATH."""
    candidates = [given] if given else []
    if os.environ.get("SAFECXX_BIN"):
        candidates.append(os.path.join(os.environ["SAFECXX_BIN"], "clang-tidy"))
    candidates.append("clang-tidy")
    for candidate in candidates:
        try:
            out = subprocess.run([candidate, "-checks=-*,safecxx-*", "-list-checks"],
                                 capture_output=True, text=True).stdout
        except OSError:
            continue
        if MARK in out and BORROW in out:
            return os.path.abspath(shutil.which(candidate) or candidate)
    fail("no clang-tidy with the Safe C++ checks found; pass --clang-tidy or set SAFECXX_BIN "
         "to the bin directory of a Safe C++ compiler")


def find_compiler(given, tidy):
    """The compiler for the last check: --clang, or the one next to clang-tidy."""
    suffix = ".exe" if tidy.lower().endswith(".exe") else ""
    candidate = given or os.path.join(os.path.dirname(tidy), "clang++" + suffix)
    path = shutil.which(candidate)
    return os.path.abspath(path) if path else None


def uncommitted(files):
    """The files among these that git says have changes not committed."""
    changed = []
    by_dir = collections.defaultdict(list)
    for file in files:
        by_dir[os.path.dirname(file)].append(file)
    for directory, names in by_dir.items():
        try:
            result = subprocess.run(["git", "status", "--porcelain", "--"] + names,
                                    cwd=directory, capture_output=True, text=True)
        except OSError:
            return []
        if result.returncode == 0:
            changed += [line[3:] for line in result.stdout.splitlines()
                        if not line.startswith(("??", "!!"))]
    return changed


def add_feature(path):
    """Put '#feature on safety' after the file's last unconditional #include."""
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
        text = f.read()
    if FEATURE_LINE.search(text):
        return False
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if text.count("\r\n") > text.count("\n") / 2 else "\n"
    depth, last_include = 0, -1
    for i, line in enumerate(lines):
        match = DIRECTIVE.match(line)
        if not match:
            continue
        name = match.group(1)
        if name in ("if", "ifdef", "ifndef"):
            depth += 1
        elif name == "endif":
            depth -= 1
        elif name in ("include", "import") and depth == 0:
            last_include = i
    if last_include >= 0:
        if not lines[last_include].endswith(("\n", "\r")):
            lines[last_include] += newline
        lines.insert(last_include + 1, newline + "#feature on safety" + newline)
    else:
        lines.insert(0, "#feature on safety" + newline + newline)
    with open(path, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write("".join(lines))
    return True


class Tidy:
    def __init__(self, tidy, build, extra, header_filter, verbose):
        self.tidy, self.build, self.extra = tidy, build, extra
        self.header_filter, self.verbose = header_filter, verbose
        # The files clang-tidy crashed on, each with the line it ended with.
        self.crashed = {}

    def run(self, check, files):
        """One pass of a check over the files; the number of fixes applied.

        The files are done one at a time, in turn: each sees the headers as
        the files before it left them, so a fix in a shared header is applied
        once, and a crash loses the fixes of one file only.
        """
        applied = 0
        for file in files:
            command = [self.tidy, f"-checks=-*,{check}", "-fix-errors", "-fix-notes"]
            if self.header_filter:
                command.append("-header-filter=" + self.header_filter)
            if self.extra is None:
                command += ["-p", self.build]
            command.append(file)
            if self.extra is not None:
                command += ["--"] + self.extra
            result = subprocess.run(command, capture_output=True, text=True, errors="replace")
            if self.verbose:
                sys.stderr.write(result.stdout + result.stderr)
            if result.returncode < 0 or "PLEASE submit a bug report" in result.stderr:
                last = result.stderr.strip().splitlines()[-1:] or ["no output"]
                self.crashed[file] = f"status {result.returncode}: {last[0]}"
            applied += sum(int(m.group(1)) for m in APPLIED.finditer(result.stdout + result.stderr))
        return applied

    def until_stable(self, check, files, max_passes, label):
        total = 0
        for number in range(1, max_passes + 1):
            applied = self.run(check, files)
            print(f"  {label}, pass {number}: {applied} fixes applied", flush=True)
            total += applied
            if not applied:
                return total
        print(f"  {label}: stopped after {max_passes} passes that each applied fixes; "
              "--max-passes allows more", flush=True)
        return total


def check_command(entry, compiler):
    """The entry's command, changed to check the file and nothing else."""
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
    return out + ["-fsyntax-only", "-w", "-ferror-limit=0", "-fno-color-diagnostics"]


def remaining_errors(jobs, root):
    """Compile each (command, directory); the errors by file and by message."""
    seen, by_file, by_kind = set(), collections.Counter(), collections.Counter()
    for command, directory in jobs:
        result = subprocess.run(command, cwd=directory, capture_output=True, text=True,
                                errors="replace")
        for line in result.stderr.splitlines():
            match = ERROR_LINE.match(line)
            if not match:
                continue
            file = os.path.normpath(os.path.join(directory, match.group(1)))
            key = (file, match.group(2), match.group(3), match.group(4))
            if key in seen:
                continue
            seen.add(key)
            by_file[os.path.relpath(file, root)] += 1
            by_kind[QUOTED.sub("'...'", match.group(4))] += 1
    return by_file, by_kind


def main():
    argv = sys.argv[1:]
    extra = None
    if "--" in argv:
        split = argv.index("--")
        argv, extra = argv[:split], argv[split + 1:]
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="*", help="only these files of the database; with "
                        "'-- FLAGS' after them, the files to fix, compiled with those flags")
    parser.add_argument("-p", dest="build", default=".",
                        help="directory with compile_commands.json (default: .)")
    parser.add_argument("--root", default=".", help="fix only code under this directory "
                        "(default: the current directory)")
    parser.add_argument("--clang-tidy", dest="tidy", help="clang-tidy with the Safe C++ checks "
                        "(default: $SAFECXX_BIN/clang-tidy, then clang-tidy on PATH)")
    parser.add_argument("--clang", help="the compiler for the last check "
                        "(default: clang++ next to clang-tidy)")
    parser.add_argument("--add-feature", action="store_true",
                        help="first add '#feature on safety' to the files that lack it, after "
                        "their last #include. Headers aren't touched")
    parser.add_argument("--no-mark-safe", action="store_true",
                        help="leave out stages 2 and 3: convert parameters, mark nothing 'safe'")
    parser.add_argument("--no-headers", action="store_true",
                        help="don't report or fix what clang-tidy finds in headers")
    parser.add_argument("--max-passes", type=int, default=12, metavar="N",
                        help="give up on a stage after N passes that each applied fixes")
    parser.add_argument("--allow-dirty", action="store_true",
                        help="run although git says some of the files have uncommitted changes")
    parser.add_argument("--no-check", action="store_true",
                        help="don't compile the files afterwards to list what is left")
    parser.add_argument("--json", metavar="FILE", help="also write the result as JSON")
    parser.add_argument("-v", "--verbose", action="store_true", help="show clang-tidy's output")
    args = parser.parse_args(argv)
    root = os.path.realpath(args.root)

    entries = {}
    if extra is not None:
        if not args.files:
            fail("name the files to fix before '--'")
        files = [os.path.realpath(f) for f in args.files]
        missing = [f for f in files if not os.path.isfile(f)]
        if missing:
            fail("no such file: " + missing[0])
    else:
        database = os.path.join(args.build, "compile_commands.json")
        try:
            with open(database, encoding="utf-8") as f:
                listed = json.load(f)
        except OSError as e:
            fail(f"{e}; pass -p with the directory of compile_commands.json, or give the "
                 "compiler flags after '--'")
        wanted = {os.path.realpath(f) for f in args.files}
        for entry in listed:
            file = os.path.realpath(os.path.join(entry["directory"], entry["file"]))
            if file in entries or not file.endswith(CXX_SUFFIXES):
                continue
            if wanted and file not in wanted:
                continue
            if not wanted and os.path.commonpath([root, file]) != root:
                continue
            entries[file] = entry
        files = list(entries)
        if not files:
            fail(f"no C++ files under {root} in {database}")

    tidy = find_tidy(args.tidy)
    if not args.allow_dirty:
        changed = uncommitted(files)
        if changed:
            fail(f"{len(changed)} of the files have changes that aren't committed "
                 f"({changed[0]}, ...). This tool rewrites files in place: commit first, or "
                 "pass --allow-dirty")

    print(f"Safe C++ migration of {len(files)} files under {root}\n", flush=True)
    added = 0
    if args.add_feature:
        added = sum(add_feature(f) for f in files)
        print(f"  '#feature on safety' added to {added} files", flush=True)
    without = [f for f in files if not has_feature(f)]
    if without:
        print(f"  {len(without)} files have no '#feature on safety' and aren't changed"
              + ("" if args.add_feature else "; --add-feature adds it"), flush=True)

    header_filter = None if args.no_headers else "^" + re.escape(root + os.sep)
    runner = Tidy(tidy, args.build, extra, header_filter, args.verbose)
    stages = {"parameters to borrows":
              runner.until_stable(BORROW, files, args.max_passes, "1. parameters to borrows")}
    if not args.no_mark_safe:
        stages["mark safe"] = runner.run(MARK, files)
        print(f"  2. mark functions safe: {stages['mark safe']} fixes applied", flush=True)
        stages["compiler fix-its"] = runner.until_stable(
            BORROW, files, args.max_passes, "3. compiler fix-its")
    total = sum(stages.values())
    print(f"\n  {total} fixes applied in all", flush=True)

    result = {"root": root, "files": len(files), "feature_added": added,
              "files_without_feature": len(without), "fixes": stages, "fixes_total": total,
              "clang_tidy_crashed": {os.path.relpath(f, root): why
                                     for f, why in sorted(runner.crashed.items())}}
    if runner.crashed:
        print(f"\n  clang-tidy crashed on {len(runner.crashed)} files, which may have fixes "
              "missing; please report it")
        for name, why in result["clang_tidy_crashed"].items():
            print(f"    {name}: {why}")
    compiler = None if args.no_check else find_compiler(args.clang, tidy)
    if not args.no_check and not compiler:
        print("\n  what is left wasn't checked: no clang++ next to clang-tidy; --clang names one")
    if compiler:
        if extra is not None:
            jobs = [([compiler] + extra + ["-fsyntax-only", "-w", "-ferror-limit=0",
                                           "-fno-color-diagnostics", f], os.getcwd())
                    for f in files]
        else:
            jobs = [(check_command(entries[f], compiler), entries[f]["directory"]) for f in files]
        by_file, by_kind = remaining_errors(jobs, root)
        left = sum(by_file.values())
        result["errors_left"] = left
        result["errors_by_file"] = dict(by_file.most_common())
        result["errors_by_message"] = dict(by_kind.most_common())
        if not left:
            print("\n  every file compiles")
        else:
            print(f"\n  left for a person: {left} errors in {len(by_file)} files")
            for kind, count in by_kind.most_common(10):
                print(f"    {count:>5}  {kind}")
            if len(by_kind) > 10:
                print(f"           and {len(by_kind) - 10} other messages")
            print("\n  files with the most errors")
            for name, count in by_file.most_common(10):
                print(f"    {count:>5}  {name}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
            f.write("\n")
    print("\nRead the diff before committing. An 'unsafe { }' the fixes added marks code the\n"
          "compiler doesn't check: narrow it, or give it a '// SAFETY:' comment that says why\n"
          "it is sound.")
    return 0


def has_feature(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return bool(FEATURE_LINE.search(f.read()))
    except OSError:
        return False


if __name__ == "__main__":
    sys.exit(main())
