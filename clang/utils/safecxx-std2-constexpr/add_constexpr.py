#!/usr/bin/env python3
"""Adds 'constexpr' to the functions of a std2 header that can take it.

Usage: add_constexpr.py AST_JSON PRISTINE_HEADER BUILT_HEADER_PATH OUT_HEADER
           [--bad FILE] [--errors LOG ...]

AST_JSON is 'clang -Xclang -ast-dump=json -Xclang -ast-dump-filter=std2' of a
file that includes the library, made with the pristine header. Every function
declared in BUILT_HEADER_PATH (the path the dump names) that is not constexpr
is a candidate, except destructors, virtual, defaulted and deleted functions,
coroutines, lambdas and local classes.

OUT_HEADER is PRISTINE_HEADER with 'constexpr ' before each candidate's
declaration, less the ones listed in the --bad file (one offset a line).
--only limits the change to line ranges of the header: the parts of the
library that can run in a constant expression. The containers that allocate,
files, clocks and shared ownership are left out, since constexpr on a member
of a class template makes the compiler instantiate it earlier, and nothing
there can be evaluated.

With --errors, each compiler error in the logs that is inside a candidate
adds that candidate to the --bad file first, so the next compile is without
it. It prints how many candidates are in and how many are out.
"""

import argparse
import bisect
import json
import re

KINDS = {"FunctionDecl", "CXXMethodDecl", "CXXConstructorDecl", "CXXConversionDecl"}


def documents(text):
    decoder = json.JSONDecoder()
    at = 0
    while True:
        while at < len(text) and text[at].isspace():
            at += 1
        if at >= len(text):
            return
        value, at = decoder.raw_decode(text, at)
        yield value


class Walker:
    def __init__(self, header):
        self.header = header
        self.file = None
        self.found = {}  # begin offset -> (end offset, name)

    def location(self, loc):
        """The offset of a location in the header, or None. Follows the
        dump's rule that a file name is given only when it changes."""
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

    def walk(self, node, in_body=False, in_lambda=False):
        if not isinstance(node, dict):
            return
        self.location(node.get("loc"))
        rng = node.get("range") or {}
        begin = self.location(rng.get("begin"))
        end = self.location(rng.get("end"))
        kind = node.get("kind")
        if kind == "CXXRecordDecl" and (node.get("definitionData") or {}).get("isLambda"):
            in_lambda = True
        inner = node.get("inner") or []
        if (kind in KINDS and begin is not None and end is not None
                and not in_body and not in_lambda
                and not node.get("isImplicit") and not node.get("constexpr")
                and not node.get("virtual") and not node.get("pure")
                and not node.get("explicitlyDefaulted")
                and not node.get("explicitlyDeleted")
                and not node.get("name", "").startswith("~")
                and node.get("name") not in ("main", "operator rel")
                and not has_kind(inner, "CoroutineBodyStmt")):
            old = self.found.get(begin)
            if old is None or end > old[0]:
                self.found[begin] = (end, node.get("name", ""))
        for child in inner:
            self.walk(child, in_body or kind == "CompoundStmt", in_lambda)


def has_kind(nodes, kind):
    for node in nodes:
        if isinstance(node, dict):
            if node.get("kind") == kind or has_kind(node.get("inner") or [], kind):
                return True
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("ast")
    parser.add_argument("pristine")
    parser.add_argument("built_path")
    parser.add_argument("out")
    parser.add_argument("--bad")
    parser.add_argument("--errors", nargs="*", default=[])
    parser.add_argument("--only", default="",
                        help="line ranges of the header to change, as "
                             "'75-855,1027-1937'; all of it if empty")
    args = parser.parse_args()

    walker = Walker(args.built_path)
    with open(args.ast, encoding="utf-8") as f:
        for doc in documents(f.read()):
            walker.walk(doc)
    with open(args.pristine, encoding="utf-8") as f:
        text = f.read()
    data = text.encode("utf-8")
    line_starts = [0] + [m.end() for m in re.finditer(b"\n", data)]

    def line_of(offset):
        return bisect.bisect_right(line_starts, offset)

    if args.only:
        ranges = [tuple(int(n) for n in part.split("-"))
                  for part in args.only.split(",")]
        walker.found = {b: v for b, v in walker.found.items()
                        if any(lo <= line_of(b) < hi for lo, hi in ranges)}

    bad = set()
    if args.bad:
        try:
            with open(args.bad) as f:
                bad = {int(line) for line in f if line.strip()}
        except FileNotFoundError:
            pass

    spans = sorted((line_of(b), line_of(e), b) for b, (e, _) in walker.found.items())
    name = re.escape(args.built_path.rsplit("/", 1)[-1])
    where = re.compile(r"(?:^|/)std2/" + name + r":(\d+):\d+: (?:fatal )?error: ")
    unplaced = []
    for log in args.errors:
        with open(log, encoding="utf-8", errors="replace") as f:
            for row in f:
                m = where.search(row)
                if not m:
                    continue
                line = int(m.group(1))
                # The innermost candidate the line is in.
                holders = [(last - first, b) for first, last, b in spans
                           if first <= line <= last]
                if holders:
                    bad.add(min(holders)[1])
                else:
                    unplaced.append(row.strip()[:160])
    if args.bad:
        with open(args.bad, "w") as f:
            f.write("".join("%d\n" % b for b in sorted(bad)))

    def after_attributes(at):
        """The declaration's range begins at its attributes, and 'constexpr'
        goes after them: '[[nodiscard]] constexpr bool f()'."""
        while data.startswith(b"[[", at):
            depth = 0
            while True:
                if data.startswith(b"[", at):
                    depth += 1
                elif data.startswith(b"]", at):
                    depth -= 1
                at += 1
                if depth == 0:
                    break
            while data[at:at + 1].isspace():
                at += 1
        return at

    out = bytearray(data)
    for begin in sorted(walker.found, reverse=True):
        if begin not in bad:
            at = after_attributes(begin)
            out[at:at] = b"constexpr "
    with open(args.out, "wb") as f:
        f.write(out)
    print("%d candidates, %d left out, %d given constexpr"
          % (len(walker.found), len(bad & set(walker.found)),
             len(set(walker.found) - bad)))
    for row in unplaced[:20]:
        print("  not in a candidate:", row)


if __name__ == "__main__":
    main()
