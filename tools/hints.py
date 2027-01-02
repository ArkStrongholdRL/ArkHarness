"""The launcher's advice and notice to the user. assets/hints.json ships with the program; the copy on main replaces it while running.

Each hint is plain text:
  at         start (before a match), device or input (on the device page)
  text       what to show
  when       {choice: [values]}, all of which must fit the page's selection: model, multi, room, via, input, system, ...
  since      first version that shows it, such as "v0.8.1"; optional
  before     first version that no longer shows it; optional
  important  true to highlight it; optional

The notice is null or {"title", "text", "since", "before"}. It opens by itself once, and again after its title or
text changes. Only the copy on main counts, so an old package never brings an old notice back.

python -m tools.hints checks the file.
"""

import hashlib
import json
from http.client import HTTPException

from harness.paths import ASSETS, ROOT
from tools.updater import TAG, fetch, version_key

FILE = ASSETS / "hints.json"
SOURCES = ("https://cnb.cool/harcochen/ArkHarness/-/git/raw/main/assets/hints.json",
           "https://raw.githubusercontent.com/ArkStrongholdRL/ArkHarness/main/assets/hints.json")
PLACES = {"start", "device", "input"}
SEEN = ROOT / "config/notice"
FIELDS = {"at", "text", "when", "since", "before", "important"}


def text(entry, key, limit):
    value = entry[key]
    if not isinstance(value, str) or not 0 < len(value) <= limit:
        raise ValueError(f"Bad {key}: {entry}")
    return value


def applies(entry, version):
    since, before = entry.get("since", "v0.0.0"), entry.get("before")
    if not TAG.fullmatch(since) or before is not None and not TAG.fullmatch(before):
        raise ValueError(f"Bad version: {entry}")
    return version_key(since) <= version_key(version) and not (before and version_key(version) >= version_key(before))


def parse(data, version):
    """The hints and the notice for this version. A file with any mistake is refused as a whole. Unknown fields are left to newer versions."""
    content = json.loads(data)
    hints, notice = content["hints"], content.get("notice")
    if not isinstance(hints, list) or len(data) > 64 * 1024:
        raise ValueError("hints.json is not a short list of hints")
    shown = []
    for hint in hints:
        when = hint.get("when", {})
        line = text(hint, "text", 120)
        if not isinstance(when, dict) or not all(isinstance(values, list) for values in when.values()):
            raise ValueError(f"Bad condition: {hint}")
        if applies(hint, version):
            shown.append(dict(at=hint["at"], text=line, when=when, important=hint.get("important") is True))
    if notice is not None:
        title, body = text(notice, "title", 40), text(notice, "text", 1000)
        # CNB ignores If-None-Match, so the content itself tells whether the notice is new.
        mark = hashlib.sha256(f"{title}\n{body}".encode()).hexdigest()[:16]
        notice = dict(title=title, text=body, id=mark, seen=seen() == mark) if applies(notice, version) else None
    return dict(hints=shown, notice=notice)


def seen():
    try:
        return SEEN.read_text(encoding="ascii")
    except (OSError, ValueError):
        return None


def see(mark):
    SEEN.parent.mkdir(exist_ok=True)
    SEEN.write_text(mark, encoding="ascii")


def local(version):
    return parse(FILE.read_bytes(), version)["hints"]


def latest(version):
    """The newest hints and notice, or None when neither site has a usable copy."""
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
