#!/bin/sh
# Double-clicked in Finder. Terminal owns the Screen Recording and Accessibility permissions.
cd "$(dirname "$0")" || exit 1
unset ARK_HARNESS_CONFIG PYTHONHOME PYTHONPATH
PATH="$PWD/runtime/bin:$PATH"
export PATH
exec runtime/bin/python3.12 -B -X utf8 -m tools.launcher_mac "$@"
