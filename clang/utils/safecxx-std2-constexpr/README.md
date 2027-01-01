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

`constexpr_coverage.py` compares the header's constexpr functions with the
functions that constant expressions ran while the tests compiled:

```sh
lit --param constexpr_trace=$PWD/trace.txt test        # the Safe C++ suite
clang++ -std=c++20 -fsyntax-only -Xclang -ast-dump=json \
  -Xclang -ast-dump-filter=std2 tu.cpp > ast.json      # tu.cpp includes <std2.h>
python3 constexpr_coverage.py ast.json <resource dir>/include/std2/core.h trace.txt --list
```

The lit parameter has every compile pass `-Xclang
-fsafecxx-constexpr-trace=FILE`, which adds a line for each function a
constant expression called and that returned. The script prints, for each
part of the header, how many of its constexpr functions are among them, and
with `--list` the ones that are not. `--fail-under PERCENT` makes it a check.

A function counts when it ran to its end once. That shows it can be
evaluated, not that each of its paths was.

A function that nothing ran is either untested or out of reach, and the
script tells the two apart. It first finds the classes whose objects a
constant expression can't hold: those with a destructor of their own (none
in std2 is constexpr), those with a member of such a type, and the aliases
of either at namespace scope. A class template is judged by its definition,
so `optional` is not held out because `optional<vector<int>>` is. A function
is then out of reach when it is a member of such a class, takes or returns
one, or declares one in its body. The percentages are of the functions
within reach; `--list` gives those that nothing ran, and
`--list-out-of-reach` the others, each with its reason, after the list of
classes and why each is held out.

The rule sees types, not calls. A function template that allocates through
a type it only names dependently (`views::chunk`), or that always calls a
function which isn't constexpr (the panic functions), still counts as within
reach and untested. So "within reach" is an upper bound, and the list of
untested functions needs a reader.
