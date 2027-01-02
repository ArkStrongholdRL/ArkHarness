#!/usr/bin/env bash
set -euo pipefail

tag=$1
version=$(sed -E 's/^v//; s/(a|b|rc)[0-9]+$//' <<< "$tag")
# These files make up the base fingerprint in tools/package_windows.py.
files=(tools/bootstrap.py packaging/Launcher.cs)
if [[ ${version##*.} == 0 ]]; then
  previous=$(git describe --tags --abbrev=0 --match "v${version}[abr]*" HEAD^ 2>/dev/null || true)
  if [[ -n $previous ]] && ! git diff --exit-code --stat "$previous" HEAD -- "${files[@]}"; then
    echo "::warning::$tag cannot be hot-updated from $previous. Its testers need the full package."
  fi
  exit 0
fi

base="v${version%.*}.0"
if ! git show-ref --verify --quiet "refs/tags/$base"; then
  echo "::error::Missing patch baseline $base. Release $base first by entering that version explicitly."
  exit 1
fi
if ! git diff --exit-code --stat "refs/tags/$base" HEAD -- "${files[@]}"; then
  echo "::error::$tag cannot be hot-updated from $base. Release it as a new minor version."
  exit 1
fi
