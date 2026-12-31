# Safe C++ progress

`safecxx_progress.py` says how much of a code base is Safe C++: how many of
its functions are `safe`, how many are in code that has the safety feature
but aren't safe yet, how many are in code without it, and how much of the
safe code is inside `unsafe` blocks.

## Running it

In a project with a `compile_commands.json`:

```sh
python3 safecxx_progress.py -p build
```

It compiles every C++ file of the database with `-fsyntax-only`, which takes
about as long as building the project without generating code, and prints:

```
Safe C++ progress for /home/me/project

  files with '#feature on safety'        34 of 120

  functions                           count  share    lines  share
    safe                                412  21.0%     9800  16.1%
    feature on, not yet safe             96   4.9%     3100   5.1%
    feature off                        1452  74.1%    48100  78.9%
    all                                1960           61000

  unsafe blocks                          57   (310 lines)
  lines the compiler checks            9540  15.6%   (safe functions, less their unsafe blocks)
  safe functions portable to Rust       371 of 412
    not portable because of: overload (18), default_argument (9)
```

followed by the same numbers for each directory, and the largest functions
that aren't safe yet, which are the ones to do next.

The compiler is the one in `$SAFECXX_BIN`, the one of the release package
the script is in, or `clang++` on `PATH` if it is a Safe C++ compiler;
`--clang` names another. The flags of each file come from
the database.

| Option | Effect |
|---|---|
| `-p DIR` | The directory with `compile_commands.json` (default: the current one) |
| `FILE...` | Only these files of the database |
| `--root DIR` | Count only code under this directory (default: the current one), which leaves out libraries that live elsewhere |
| `--by-dir DEPTH` | Break the numbers down by directory to this depth; 0 for none |
| `--top N` | List the N largest functions that aren't safe (default 10) |
| `--json FILE` | Also write the numbers as JSON |
| `--fail-under PERCENT` | Exit with status 1 if the share of safe functions is below this, for a build that must not go backwards |
| `--reports REPORT...` | Add up reports already written with `-Xclang -fsafecxx-port-report=`, instead of compiling |

## What is counted

A function is counted once, where it is defined, however many files include
it. A lambda is part of the function it is written in. Templates are counted
as written, not once per instantiation. Functions in system headers, and in
files outside `--root`, are left out.

- **safe**: declared `safe`.
- **feature on, not yet safe**: in a file with `#feature on safety`, not
  declared `safe`.
- **feature off**: in a file without the feature.
- **unsafe blocks**: `unsafe { }` statements; one inside another is part of
  the outer one. An `unsafe` condition, mem-initializer or match arm is not
  counted.
- **lines the compiler checks**: the lines of safe functions, less the lines
  of the unsafe blocks in them.

A file that doesn't compile is listed and not counted.

## What the numbers don't say

They measure conversion, not safety. What is inside an `unsafe` block is not
checked however large the share of safe functions is, and the compiler is
experimental: it accepts some code that isn't safe.
