# Safe C++ unsafe audit

`safecxx_unsafe_audit.py` lists every unsafe region of a code base, for a
review: where it is, which function it is in, and the reason given for it.

An unsafe region is code the compiler doesn't check. Safe C++ has four:

| Region | Written |
|---|---|
| block | `unsafe { x = *p; }` |
| condition | `if (unsafe *p > 0)`, and the same in `while`, `switch` and `for` |
| mem-initializer | `S(const int* p) safe : unsafe value(*p) {}` |
| match arm | `.circle(r) => unsafe r * *scale;` |

The reason is a comment that starts `SAFETY:` on the lines immediately above
the region, as in Rust:

```cpp
// SAFETY: p comes from v.data(), and i < v.size() was checked above.
unsafe { x = p[i]; }
```

## Running it

In a project with a `compile_commands.json`:

```sh
python3 safecxx_unsafe_audit.py -p build
```

It compiles every C++ file of the database with `-fsyntax-only` and prints:

```
Unsafe regions under /home/me/project

src/buffer.cpp
     26  block, in Buffer::read
         unsafe { return *p; }
         SAFETY: the caller passes a pointer to a live int.
     32  block, in Buffer::sum
         unsafe { total = *p; }
         no SAFETY comment
     36  condition, in Buffer::sum
         for (int i = 1; unsafe i < *p; ++i) {
         SAFETY: p has n elements, and i stays below n.

  unsafe regions                 7   (10 lines)
    block                        3
    condition                    2
    mem-initializer              1
    match arm                    1
  with a SAFETY comment          5   71.4%
  without one                    2

  files with the most regions without a SAFETY comment
        2  src/buffer.cpp
```

The compiler is the one in `$SAFECXX_BIN`, or `clang++` on `PATH` if it is a
Safe C++ compiler; `--clang` names another. A file that doesn't compile
still gives its list, as long as the compiler gets through it.

## Options

| Option | |
|---|---|
| `-p DIR` | The directory with `compile_commands.json`. Default: the current directory |
| `--root DIR` | List only code under this directory. Default: the current directory |
| `--missing` | List only the regions without a `SAFETY:` comment |
| `--summary` | Print the counts only |
| `--markdown FILE` | Also write a checklist for a review, one box for each region |
| `--json FILE` | Also write the list as JSON |
| `--fail-undocumented` | Exit with status 1 if a region has no `SAFETY:` comment, for a build that must not gain one |
| `--reports FILE...` | List from reports already written with `-Xclang -fsafecxx-port-report=FILE` |
| `-j N` | Compile N files at once. Default: every core |

## What counts

- A region inside an unsafe block is part of the block, and is not listed
  on its own.
- A region in a header is listed once, however many files include it. One
  in a template is listed once, where the template is written.
- The comment must be directly above the line the region starts on: line
  comments with no blank line between them and the region, or one block
  comment. Its text must start with `SAFETY:`. A comment at the end of the
  region's own line doesn't count.
- A lambda's regions are listed under the function the lambda is written in.

## What it doesn't tell you

The list says where the unchecked code is and what was claimed for it. It
doesn't say whether a claim is true, and a comment that only restates the
code passes. Reading each reason against its code is the review.

A code base fresh from `safecxx_migrate.py` has many regions and no
comments: leveldb's 39 files come out with 1,709. Most are worth removing,
by making the function that is called safe or by using a borrow for the
pointer, before any comment is written.
