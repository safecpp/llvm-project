# Safe C++ migrate

`safecxx_migrate.py` applies every automatic Safe C++ fix to a code base in
one command. It runs the clang-tidy checks and the compiler's fix-its in the
order that works, repeats each stage until it changes nothing, and then says
what is left for a person.

## Running it

In a project with a `compile_commands.json`, on a tree whose changes are
committed:

```sh
python3 safecxx_migrate.py -p build -j 16
```

It rewrites the files in place and prints:

```
Safe C++ migration of 39 files under /home/me/project

  1. parameters to borrows, pass 1: 943 fixes applied (39 files run)
  1. parameters to borrows, pass 2: 62 fixes applied (38 files run)
  1. parameters to borrows, pass 3: 2 fixes applied (36 files run)
  1. parameters to borrows, pass 4: 0 fixes applied (6 files run)
  2. mark functions safe: 579 fixes applied (39 files run)
  3. compiler fix-its, pass 1: 1714 fixes applied (39 files run)
  3. compiler fix-its, pass 2: 12 fixes applied (38 files run)
  3. compiler fix-its, pass 3: 0 fixes applied (6 files run)

  3312 fixes applied in all

  left for a person: 279 errors in 42 files
       50  calling '...', which is not '...', is unsafe in a safe context
       40  cannot initialize a parameter of type '...' with an lvalue of type '...'
      ...

  files with the most errors
       52  db/version_set.cc
      ...
```

For a few files without a database, give the compiler flags after `--`:

```sh
python3 safecxx_migrate.py src/a.cpp src/b.cpp -- -std=c++20 -Iinclude
```

clang-tidy is the one in `$SAFECXX_BIN`, the one of the release package the
script is in, or `clang-tidy` on `PATH` if it has the Safe C++ checks;
`--clang-tidy` names another. The compiler for the last
check is the `clang++` next to it.

## What it does

| Stage | What runs | Repeats |
|---|---|---|
| 1 | `safecxx-param-to-borrow` and the compiler's fix-its: reference and pointer parameters become borrows, call sites follow, `mut` and `cpy` are written where the compiler asks | until a pass applies nothing |
| 2 | `safecxx-mark-safe`: every function in safety code gets `safe` | once |
| 3 | The compiler's fix-its for the errors stage 2 exposed, among them an unsafe region for each unsafe operation: `unsafe { }` around its statement, or `unsafe` before its condition or mem-initializer | until a pass applies nothing |
| 4 | Each file is compiled, and the errors that are left are counted by message and by file | once |

Parameters come before `safe` because a legacy reference used in a safe
function is an error that has no fix. A stage is repeated because a fix can
make the next one possible: a call resolves once `mut` is written, and only
then can its parameter be rewritten.

clang-tidy runs on one file at a time, in turn. Each file sees the headers as
the files before it left them, so a fix in a shared header is applied once.
A pass leaves out the files that nothing has changed for: a file is run again
only when it, or a header it includes, is not as it was when the check last
ran on it. The first pass of a stage takes about as long as compiling the
project on one core, and the later ones much less.

## Running it faster: `-j`

```sh
python3 safecxx_migrate.py -p build -j 16
```

With `-j N`, N clang-tidy processes run at once. None of them changes a
file: each writes the fixes it would make, and the script applies the fixes
of all of them together. A fix is applied whole or not at all, one that
several files report is applied once, and one that overlaps a fix already
taken waits for the next pass. It needs the Python module `yaml` (PyYAML).

On leveldb (39 files, 16 cores) the run takes under 30 seconds with `-j 16`
and about 4 minutes without. The two results aren't the same text: where
two fixes can't both be applied, the order decides which one is, so a few
lines differ (40 of leveldb's). Both are complete, with about the same
number of errors left.

The count of fixes differs too. Without `-j` it is clang-tidy's count, of
single edits; with `-j` it is the number of diagnostics fixed.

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
| `-j N` | Run N clang-tidy processes at once. Needs PyYAML |
| `--max-passes N` | Give up on a stage after N passes that each applied fixes. Default: 30 |
| `--no-check` | Leave out stage 4 |
| `--allow-dirty` | Run although git says some of the files have uncommitted changes |
| `--json FILE` | Also write the counts as JSON |
| `-v` | Show clang-tidy's output |

## After it

- **Read the diff.** The fixes keep what the program does. Some make a
  choice a person may want to change: an `unsafe { }` block is as wide as the
  statement, and a lifetime the tool introduces is shared by every borrow of
  the function.
- **Each `unsafe` the fixes added is code the compiler doesn't check**, and
  there are many: about 1,700 in leveldb's 39 files. The run turns errors
  into unsafe regions; it doesn't make the code safe. Narrow each one or
  rewrite the code so it isn't needed; where it stays, put a `// SAFETY:`
  comment immediately above it that says why it is sound.
  `safecxx_progress.py` counts them.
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
  The compiler's guesses at a misspelled name ("did you mean") are never
  applied, so such a file is left with its error.
- If clang-tidy crashes on a file, that file may have fixes missing. The run
  goes on and lists the file at the end.
