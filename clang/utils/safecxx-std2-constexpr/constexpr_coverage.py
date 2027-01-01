#!/usr/bin/env python3
"""Which constexpr functions of a std2 header the tests evaluate.

Usage: constexpr_coverage.py AST_JSON HEADER TRACE [TRACE ...]
           [--list] [--json FILE] [--fail-under PERCENT]

AST_JSON is 'clang -Xclang -ast-dump=json -Xclang -ast-dump-filter=std2' of a
file that includes the library. HEADER is the header as that dump names it.
Each TRACE is a file written with -Xclang -fsafecxx-constexpr-trace=FILE: the
functions that constant expressions called and that returned. To have the
whole test suite write one: lit --param constexpr_trace=FILE test.

A function counts when a constant expression ran it to its end at least
once. That says it can be evaluated, not that every path of it was.
"""

import argparse
import bisect
import json
import os
import re
import sys

# The script beside this one; Python may be set not to look there itself.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from add_constexpr import KINDS, documents  # noqa: E402


class Collector:
    def __init__(self, header):
        self.header = header
        self.file = None
        self.found = {}  # name offset -> name

    def location(self, loc):
        if not isinstance(loc, dict):
            return None
        if "spellingLoc" in loc or "expansionLoc" in loc:
            for part in ("spellingLoc", "expansionLoc"):
                self.location(loc.get(part))
            return None
        if "file" in loc:
            self.file = loc["file"]
        if self.file != self.header or "offset" not in loc:
            return None
        return loc["offset"]

    def walk(self, node, in_body=False):
        if not isinstance(node, dict):
            return
        at = self.location(node.get("loc"))
        rng = node.get("range") or {}
        self.location(rng.get("begin"))
        self.location(rng.get("end"))
        kind = node.get("kind")
        inner = node.get("inner") or []
        if (kind in KINDS and at is not None and not in_body
                and node.get("constexpr") and not node.get("isImplicit")
                and any(isinstance(c, dict) and c.get("kind") == "CompoundStmt"
                        for c in inner)):
            self.found.setdefault(at, node.get("name", ""))
        for child in inner:
            self.walk(child, in_body or kind == "CompoundStmt")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("ast")
    parser.add_argument("header")
    parser.add_argument("traces", nargs="+")
    parser.add_argument("--list", action="store_true",
                        help="list the functions no constant expression ran")
    parser.add_argument("--json")
    parser.add_argument("--fail-under", type=float)
    args = parser.parse_args()

    collector = Collector(args.header)
    with open(args.ast, encoding="utf-8") as f:
        for doc in documents(f.read()):
            collector.walk(doc)
    with open(args.header, "rb") as f:
        data = f.read()
    starts = [0] + [m.end() for m in re.finditer(b"\n", data)]
    text_lines = data.decode("utf-8", "replace").split("\n")

    def place(offset):
        line = bisect.bisect_right(starts, offset)
        return line, offset - starts[line - 1] + 1

    # The parts of the header, from its '// name.h' lines.
    sections = [(i + 1, m.group(1)) for i, row in enumerate(text_lines)
                if (m := re.match(r"// ([a-z_0-9/]+\.h)$", row))]

    def section_of(line):
        name = "(top)"
        for first, title in sections:
            if first > line:
                break
            name = title
        return name

    suffix = "/std2/" + args.header.rsplit("/", 1)[-1]
    ran = set()
    for trace in args.traces:
        with open(trace, encoding="utf-8", errors="replace") as f:
            for row in f:
                where = row.split("\t", 1)[0]
                m = re.match(r"(.*):(\d+):(\d+)$", where)
                if m and m.group(1).endswith(suffix):
                    ran.add((int(m.group(2)), int(m.group(3))))

    functions = sorted((place(at), name) for at, name in collector.found.items())
    by_section = {}
    missing = []
    for (line, col), name in functions:
        entry = by_section.setdefault(section_of(line), [0, 0])
        entry[1] += 1
        if (line, col) in ran:
            entry[0] += 1
        else:
            missing.append((line, name))
    done = sum(e[0] for e in by_section.values())
    total = len(functions)
    percent = 100.0 * done / total if total else 100.0

    print("constexpr functions of %s that a constant expression ran"
          % args.header.rsplit("/", 1)[-1])
    print("  %-22s %5s %5s %6s" % ("part", "ran", "of", ""))
    for first, title in [(0, "(top)")] + sections:
        if title in by_section:
            got, count = by_section.pop(title)
            print("  %-22s %5d %5d %5.0f%%" % (title, got, count, 100.0 * got / count))
    print("  %-22s %5d %5d %5.1f%%" % ("all", done, total, percent))
    if args.list:
        print("\nnot run in any constant expression:")
        for line, name in missing:
            print("  %6d  %s" % (line, name))
    if args.json:
        with open(args.json, "w") as f:
            json.dump({"ran": done, "total": total,
                       "missing": [{"line": l, "name": n} for l, n in missing]},
                      f, indent=1)
    if args.fail_under is not None and percent < args.fail_under:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
