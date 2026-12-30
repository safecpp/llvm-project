# Safe C++ for Clang

This is a fork of [LLVM](https://github.com/llvm/llvm-project) whose Clang
implements Safe C++: a memory-safe dialect of C++ with a borrow checker, in
the style of Rust, that lives in the same files and the same build as
ordinary C++.

The design is the Safe C++ proposal
([P3390](https://safecpp.org/draft.html), by Sean Baxter and Christian
Mazakas), first implemented in the Circle compiler. This fork implements it
in Clang. The work is on the `safecxx` branch; `main` is unmodified LLVM
trunk.

The website, <https://safecpp.github.io>, has the guide, the std2 reference
and a playground that runs the compiler in the browser.

**Status: experimental.** The compiler passes Clang's test suite and a suite
of its own, and four small libraries have been ported with it, but it has
[known limitations](#known-limitations) and no stable release. Don't rely on
it for security yet.

## Why this exists, and what to expect

- **It is a stepping stone from C++ to Rust.** Porting C++ to Rust often
  stalls on the borrow checker, which rejects ways of writing code that are
  ordinary in C++. This project lets you reshape the code while it is still
  C++, with the same checks, until it is in a form that can be converted to
  Rust mechanically.
- **It finds bugs in C++ code.** Putting existing code under the checker
  turns up dangling references, invalidated iterators and use after move,
  whether or not you ever port it.
- **It is not fully sound.** C++ is very large, and how its features interact
  is close to impossible to map completely, let alone test. I have built a
  decent test suite, and the more I prod and poke at the compiler, the more
  unsafe code I find that it accepts. Treat a clean compile as strong
  evidence, not as proof.
- **There will be no standards paper from me.** This is never going to be
  accepted by the C++ committee, so I am not going to write one. If someone
  else wants to, feel free.
- **It was written largely with AI.** The design is other people's work, the
  Safe C++ proposal and Rust above all. AI was used heavily to implement
  what they had already designed.
- **std2 follows Rust's standard library.** That is deliberate: the point is
  to make converting C++ to Rust easier, so the library's types and
  interfaces line up with the ones the code will use after the port.

## What it looks like

A file opts in with `#feature on safety`. A function marked `safe` can't do
anything that could break memory safety, and the compiler checks every
borrow.

```cpp
#feature on safety
#include <std2.h>

int main() safe {
  std2::vector<std2::string> names { };
  mut names.push_back(std2::string("Ada"));
  mut names.push_back(std2::string("Grace"));

  for (const std2::string^ name : names)
    std2::println(name.str());

  std2::string first = cpy names[0];   // an explicit copy
  std2::string moved = rel first;      // first is gone from here on
  std2::println(moved.str());
}
```

The bug that leaves a dangling reference in C++ doesn't compile:

```cpp
const int^ first = v.front();   // borrows from v
mut v.push_back(2);             // may reallocate
std2::println(*first);
```

```
error: cannot mutably borrow 'v' while it is borrowed
    9 |   mut v.push_back(2);
      |   ^
note: shared borrow of 'v' created here
    8 |   const int^ first = v.front();
      |                      ^
note: borrow later used here, through 'first'
   10 |   std2::println(*first);
      |                 ^
```

Operations the compiler can't check, such as dereferencing a raw pointer, are
errors in a `safe` function unless they are inside an `unsafe { }` block.

Existing C++ keeps compiling unchanged. A file without `#feature on safety`
is ordinary C++, and the two kinds of file include and call each other, so a
codebase can move over one file or one function at a time.

## The language

| Piece | Spelling |
|---|---|
| Safe functions and unsafe blocks | `void f() safe`, `unsafe { ... }` |
| Borrows, checked by the compiler | `T^` (mutable), `const T^` (shared), `^x`, `^const x` |
| Lifetime parameters | `auto f/(a)(const T^/a x) -> const T^/a` |
| Explicit mutation, copy and move | `mut x.f()`, `cpy x`, `rel x` (a destructive move) |
| Sum types and pattern matching | `choice`, `match` |
| Interfaces (Rust's traits) | `interface`, `impl`, with `send` and `sync` for threads |
| Tuples, arrays and slices | `(T, U)`, `[T; N]`, `[T; dyn]` |
| A safe standard library | `std2`: `vector`, `string`, `map`, `box`, `arc`, `mutex`, ... |
| Core interfaces for generic code | `cloneable`, `equal`, `ordered`, `hashable`, `display`, `default_value`, `error` |

Safe code has no undefined behaviour to fall into: an out-of-bounds subscript
or an integer division by zero panics, which writes a message to standard
error and aborts.

[clang/docs/SafeCxx.md](clang/docs/SafeCxx.md) is the reference: the rules
for safe functions and borrows, the std2 headers, every option, and the full
list of limitations.

## Building

Packages for Linux and Windows on x86-64 are on the
[releases page](https://github.com/safecpp/llvm-project/releases). The
Windows one is much less tested: see [known limitations](#known-limitations).

To build from source you need CMake, Ninja, Python 3 and a C++ compiler that
can build LLVM. The commands below are for Linux.

```sh
git clone --branch safecxx --depth 1 https://github.com/safecpp/llvm-project.git
cd llvm-project

cmake -G Ninja -S llvm -B build \
  -DCMAKE_BUILD_TYPE=Release \
  -DLLVM_ENABLE_ASSERTIONS=ON \
  -DLLVM_ENABLE_PROJECTS="clang;clang-tools-extra" \
  -DLLVM_TARGETS_TO_BUILD=X86

ninja -C build clang clangd clang-tidy clang-format
```

Linking LLVM uses a lot of memory. If the build exhausts it, pass `-j N` to
Ninja with a smaller number of jobs.

If the built compiler can't find the C++ standard library headers (it happens
on Fedora, where Clang picks a cross-toolchain directory), put a
`clang++.cfg` next to the binary that names your GCC installation, for
example `--gcc-install-dir=/usr/lib/gcc/x86_64-redhat-linux/16`.

## Using it

```sh
build/bin/clang++ -std=c++20 hello.cpp -o hello
```

Safe C++ needs C++20 or later and no other flag: `#feature on safety` in the
source turns it on for that file. `<std2.h>` is installed with the compiler's
own headers, so it needs no include path.

The compiler uses your system's C++ standard library, and std2 needs one
that has `<format>`: GCC 13's or later, or libc++. With an older one,
`#include <std2.h>` stops with "'format' file not found".

`import std2;` gives the same library as `#include <std2.h>` and compiles
much faster, because std2 is parsed only once. Build the module first, with
the language standard and the exception setting your program uses:

```sh
CXX=build/bin/clang++
$CXX -std=c++20 --precompile -o std2.pcm "$($CXX -print-resource-dir)/include/std2/std2.cppm"
$CXX -std=c++20 -c std2.pcm -o std2.o
$CXX -std=c++20 -fmodule-file=std2=std2.pcm hello.cpp std2.o -o hello
```

| Option | Effect |
|---|---|
| `-fsafecxx-apinotes=<file>` | Loads your own list of functions to treat as safe |
| `-fsafecxx-no-panic` | Removes the run-time checks (array bounds, division by zero) |
| `-fsafecxx-overflow-panic` | Signed overflow and an out-of-range shift count panic; without it they wrap around |
| `-Wsafecxx-rust-portability` | Warns where safe code uses a C++ feature that has no Rust equivalent |

Code that must also build with other compilers can use the macros in
`<safecxx_compat.h>`, which expand to `safe` and `unsafe` here and to nothing
elsewhere.

## Tools

- **clangd** understands the dialect, so editors show the safe-context and
  borrow-checker errors as you type.
- **clang-tidy** has a `safecxx` module for migrating existing code:
  `safecxx-mark-safe` adds `safe` to functions, so that the compiler then
  names each operation left to rewrite, and `safecxx-param-to-borrow`
  rewrites reference and pointer parameters to borrows together with their
  call sites. `safecxx-panicking-call` is for code that must not abort: it
  reports std2 calls that can panic and names the form that returns the
  failure instead.
- **clang-format** lays out the new syntax after a `#feature on safety` line.
- **The compiler's fix-it hints** cover the common errors: wrapping an
  operation in an `unsafe` block, introducing a lifetime parameter, and
  adding an outlives constraint.
- **The adapter kit**
  ([clang/utils/safecxx-adapter-kit](clang/utils/safecxx-adapter-kit))
  generates the glue for porting one safe function at a time to Rust and
  comparing the two implementations.

## Where the code is

The fork's own code is in files with `SafeCxx` in their names, so
`git ls-files '*SafeCxx*' '*safecxx*'` lists nearly all of it.

| Path | Contents |
|---|---|
| `clang/lib/Parse/ParseSafeCxx*.cpp` | Parsing of the new syntax |
| `clang/lib/Sema/SemaSafeCxx*.cpp` | Safe contexts, lifetimes, ownership, interfaces, `match` |
| `clang/lib/Analysis/SafeCxx/` | The borrow checker: its intermediate representation, initialization analysis and region inference |
| `clang/lib/CodeGen/CGSafeCxx*.cpp` | Code generation: relocation, drops, panics |
| `clang/lib/Headers/std2.h`, `std2/` | The std2 library: the umbrella header, its parts and the module |
| `clang-tools-extra/clang-tidy/safecxx/` | The clang-tidy checks |
| `clang/docs/SafeCxx.md` | The reference documentation |

## Known limitations

The full list is in [clang/docs/SafeCxx.md](clang/docs/SafeCxx.md#limitations).
The ones that matter most:

- Safe code cannot throw or catch. An exception that reaches a safe function
  from the code it calls ends the program, and a panic can't be caught.
- Linux on x86-64 is the platform the compiler is developed and tested on.
  Windows on x86-64 is built and released too, but is much less tested: each
  release compiles and runs one program there, and the test suite has not
  been run on it.
- C++26 contracts are not available, and expansion statements
  (`template for`) are rejected where the safety feature is on.
- Coroutines and a few other constructs the borrow checker does not follow
  need an `unsafe` block in a safe function.

## Differences from the proposal and from Circle

The fork follows the proposal with a small number of deliberate differences.
For example, copying a mutable borrow reborrows it, as in Rust, instead of
duplicating it, and relocation is always a bitwise move. They are listed in
[clang/docs/SafeCxx.md](clang/docs/SafeCxx.md#differences-from-the-proposal).

## Credits and licences

- Clang and LLVM: Apache License 2.0 with LLVM exceptions. The fork's changes
  to them are under the same licence.
- The Safe C++ design and the original std2 library: Sean Baxter and
  Christian Mazakas, <https://github.com/cppalliance/safe-cpp>, Boost
  Software License 1.0. `std2.h` in this fork is derived from it and is under
  that licence.

This fork is not part of the LLVM project and is not endorsed by it. For
LLVM itself, see <https://github.com/llvm/llvm-project> and
[Getting Started with LLVM](https://llvm.org/docs/GettingStarted.html).
