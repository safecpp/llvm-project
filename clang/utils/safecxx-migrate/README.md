# Safe C++ migrate

`safecxx_migrate.py` applies every automatic Safe C++ fix to a code base in
one command. It runs the clang-tidy checks and the compiler's fix-its in the
order that works, repeats each stage until it changes nothing, and then says
what is left for a person.

## Running it

In a project with a `compile_commands.json`, on a tree whose changes are
committed:

```sh
python3 safecxx_migrate.py -p build
```

It rewrites the files in place and prints:

```
Safe C++ migration of 39 files under /home/me/project

  1. parameters to borrows, pass 1: 575 fixes applied
  1. parameters to borrows, pass 2: 163 fixes applied
  ...
  2. mark functions safe: 991 fixes applied
  3. compiler fix-its, pass 1: 258 fixes applied
  3. compiler fix-its, pass 2: 122 fixes applied
  ...

  2435 fixes applied in all

  left for a person: 2526 errors in 49 files
      796  dereferencing a pointer is unsafe in a safe context
      587  calling '...', which is not '...', is unsafe in a safe context
      ...

  files with the most errors
      654  db/version_set.cc
      ...
```

For a few files without a database, give the compiler flags after `--`:

```sh
python3 safecxx_migrate.py src/a.cpp src/b.cpp -- -std=c++20 -Iinclude
```

clang-tidy is the one in `$SAFECXX_BIN`, or `clang-tidy` on `PATH` if it has
the Safe C++ checks; `--clang-tidy` names another. The compiler for the last
check is the `clang++` next to it.

## What it does

| Stage | What runs | Repeats |
|---|---|---|
| 1 | `safecxx-param-to-borrow` and the compiler's fix-its: reference and pointer parameters become borrows, call sites follow, `mut` and `cpy` are written where the compiler asks | until a pass applies nothing |
| 2 | `safecxx-mark-safe`: every function in safety code gets `safe` | once |
| 3 | The compiler's fix-its for the errors stage 2 exposed, among them an `unsafe { }` block around each statement with an unsafe operation | until a pass applies nothing |
| 4 | Each file is compiled, and the errors that are left are counted by message and by file | once |

Parameters come before `safe` because a legacy reference used in a safe
function is an error that has no fix. A stage is repeated because a fix can
make the next one possible: a call resolves once `mut` is written, and only
then can its parameter be rewritten.

clang-tidy runs on one file at a time, in turn. Each file sees the headers as
the files before it left them, so a fix in a shared header is applied once.
That makes a pass take about as long as compiling the project on one core.

Only code with `#feature on safety` is changed. `--add-feature` first adds
the directive to the source files that lack it, after their last `#include`.
It doesn't touch headers: a header takes the directive when the files that
include it are ready, which is a person's decision.

## Options

| Option | |
|---|---|
| `-p DIR` | The directory with `compile_commands.json`. Default: the current directory |
| `--root DIR` | Fix only code under this directory. Default: the current directory |
| `--add-feature` | Add `#feature on safety` to the source files that lack it |
| `--no-mark-safe` | Stage 1 only: convert parameters and mark nothing `safe` |
| `--no-headers` | Don't report or fix what clang-tidy finds in headers |
| `--max-passes N` | Give up on a stage after N passes that each applied fixes. Default: 12 |
| `--no-check` | Leave out stage 4 |
| `--allow-dirty` | Run although git says some of the files have uncommitted changes |
| `--json FILE` | Also write the counts as JSON |
| `-v` | Show clang-tidy's output |

## After it

- **Read the diff.** The fixes keep what the program does. Some make a
  choice a person may want to change: an `unsafe { }` block is as wide as the
  statement, and a lifetime the tool introduces is shared by every borrow of
  the function.
- **Each `unsafe { }` the fixes added is code the compiler doesn't check.**
  Narrow it or rewrite the code so it isn't needed; where it stays, put a
  `// SAFETY:` comment immediately above it that says why it is sound.
- **The errors that are left need a person**, or an AI coding agent with the
  Safe C++ skill: calls to functions that aren't `safe` yet, legacy
  references in locals and members, pointers that own memory.
- `safecxx_progress.py`, in `clang/utils/safecxx-progress`, says how much of
  the code base is safe afterwards.

## What it doesn't do

- It doesn't change `std::` types to `std2::` ones, or `new` and `delete` to
  `std2::box`.
- It doesn't rewrite a pointer or written-reference parameter of a function
  that other files can call: the calls are out of its reach. The check
  reports these.
- A file that doesn't compile as plain C++ before the run can't be fixed.
- If clang-tidy crashes on a file, that file may have fixes missing. The run
  goes on and lists the file at the end.
