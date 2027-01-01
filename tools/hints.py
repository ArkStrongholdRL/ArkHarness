"""The launcher's advice to the user. assets/hints.json ships with the program; the copy on main replaces it while running.

Each hint is plain text:
  at         start (before a match), device or input (on the device page)
  text       what to show
  when       {choice: [values]}, all of which must fit the page's selection: model, multi, room, via, input, system, ...
  since      first version that shows it, such as "v0.8.1"; optional
  before     first version that no longer shows it; optional
  important  true to highlight it; optional

python -m tools.hints checks the file.
"""

import json
from http.client import HTTPException

from harness.paths import ASSETS
from tools.updater import TAG, fetch, version_key

FILE = ASSETS / "hints.json"
SOURCES = ("https://cnb.cool/harcochen/ArkHarness/-/git/raw/main/assets/hints.json",
           "https://raw.githubusercontent.com/ArkStrongholdRL/ArkHarness/main/assets/hints.json")
PLACES = {"start", "device", "input"}
FIELDS = {"at", "text", "when", "since", "before", "important"}


def parse(data, version):
    """The hints for this version. A file with any mistake is refused as a whole. Unknown fields are left to newer versions."""
    hints = json.loads(data)["hints"]
    if not isinstance(hints, list) or len(data) > 64 * 1024:
        raise ValueError("hints.json is not a short list of hints")
    shown = []
    for hint in hints:
        when = hint.get("when", {})
        if not isinstance(hint["text"], str) or not 0 < len(hint["text"]) <= 120:
            raise ValueError(f"Bad text: {hint}")
        if not isinstance(when, dict) or not all(isinstance(values, list) for values in when.values()):
            raise ValueError(f"Bad condition: {hint}")
        since, before = hint.get("since", "v0.0.0"), hint.get("before")
        if not TAG.fullmatch(since) or before is not None and not TAG.fullmatch(before):
            raise ValueError(f"Bad version: {hint}")
        if version_key(since) <= version_key(version) and not (before and version_key(version) >= version_key(before)):
            shown.append(dict(at=hint["at"], text=hint["text"], when=when, important=hint.get("important") is True))
    return shown


def local(version):
    return parse(FILE.read_bytes(), version)


def latest(version):
    """The newest hints, or None when neither site has a usable copy."""
    for url in SOURCES:
        try:
            return parse(fetch(url, timeout=5), version)
        except (OSError, HTTPException, ValueError, LookupError, TypeError, AttributeError):
            continue
    return None


if __name__ == "__main__":
    for hint in json.loads(FILE.read_bytes())["hints"]:
        if hint["at"] not in PLACES or not hint.keys() <= FIELDS:
            raise SystemExit(f"Unknown place or field: {hint}")
    print(len(local("v999.0.0")), "hints")
