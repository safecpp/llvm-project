// A package built by safecxx-release.yml must compile and run this program,
// and it must print 42.
#feature on safety
#include <std2.h>

int main() safe {
  std2::vector<int> v { };
  mut v.push_back(40);
  mut v.push_back(2);
  std2::println(v[0] + v[1]);
}
