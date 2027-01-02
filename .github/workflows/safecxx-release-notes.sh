#!/bin/sh
# Prints the section of SAFECXX_CHANGELOG.md for a version, without its
# heading: the lines between '## <version>' and the next '## ' heading. A
# pre-release suffix is ignored, so 0.2.0-rc1 prints the section of 0.2.0.
# Fails when the section is missing or empty.
#
#   safecxx-release-notes.sh <version> [<changelog>]

set -eu

version=${1:?usage: safecxx-release-notes.sh <version> [<changelog>]}
changelog=${2:-$(dirname "$0")/../../SAFECXX_CHANGELOG.md}
base=${version%%-*}

notes=$(awk -v heading="## $base" '
  $0 == heading            { found = 1; next }
  found && /^## /          { exit }
  found && !body && !NF    { next }
  found                    { body = 1; print }
' "$changelog")

if [ -z "$notes" ]; then
  echo "$changelog has no section '## $base', or an empty one" >&2
  exit 1
fi

printf '%s\n' "$notes"
