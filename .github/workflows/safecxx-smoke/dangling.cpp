// A package built by safecxx-release.yml must refuse this program: the
// vector is changed while 'first' borrows from it.
#feature on safety
#include <std2.h>

int main() safe {
  std2::vector<int> v { };
  mut v.push_back(1);
  const int^ first = v[0];
  mut v.push_back(2);
  std2::println(*first);
}
