# Adding constexpr to std2

`add_constexpr.py` puts `constexpr` on the functions of a std2 header that
can take it. The header was changed with it once; run it again after adding
many functions, or to widen the parts of the library it covers.

It reads the compiler's own account of the header, so it finds every
function, and it lets the compiler say which ones can't be `constexpr`:

1. Dump the syntax tree of a file that includes the library:
   `clang++ -std=c++20 -fsyntax-only -Xclang -ast-dump=json -Xclang -ast-dump-filter=std2 tu.cpp > ast.json`
2. Run the script. It writes a copy of the header with `constexpr` before
   each function that lacks it, in the line ranges given with `--only`.
3. Compile with that copy and give the errors back with `--errors`. Each
   function with an error in it is left out of the next copy. Repeat until
   it compiles, then run the test suite.

Only the parts of the library that can run in a constant expression are
covered: text views, `optional`, `expected`, slices, tuples, the algorithms
and views over them, numbers, and the interfaces of the built-in types. The
containers that allocate, files, clocks and shared ownership are not.
`constexpr` on a member of a class template makes the compiler instantiate
it earlier, which changed an error in one of the map tests, and nothing in
those parts could be evaluated anyway.

## Which of them the tests evaluate

The compiler records the functions that constant expressions ran
(`-Xclang -fsafecxx-constexpr-trace=FILE`). The script that compares such a
record with the header's constexpr functions, and tells the untested ones
from those out of reach of a constant expression, is with the tests:
`tools/constexpr-coverage.py` in the tests' repository, described in
`tools/README.md` there.
