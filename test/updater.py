"""Stage, apply and roll back a hot update in a throwaway portable layout."""

import hashlib
import json
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch

from tools import bootstrap, updater


def sha(data):
    return hashlib.sha256(data).hexdigest()


def layout(root):
    names = {}

    def paths(base):
        return {"ROOT": base, "VERSION": base / "version.json", "UPDATE": base / "update",
                "PENDING": base / "update/pending", "ROLLBACK": base / "update/rollback"}

    names.update(paths(root))
    return names


def install(root, files, base="b1", version="0.2.0"):
    for name, data in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    manifest = {"version": version, "base": base, "files": {name: sha(data) for name, data in files.items()}}
    (root / "version.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


def publish(site, tag, files, base="b1"):
    folder = Path(tempfile.mkdtemp(dir=site))
    manifest = {"version": tag[1:], "base": base, "files": {name: sha(data) for name, data in files.items()}}
    (folder / "update.json").write_text(json.dumps(manifest), encoding="utf-8")
    with zipfile.ZipFile(folder / "update.zip", "w") as bundle:
        for name, data in files.items():
            bundle.writestr(name, data)
    return {"tag_name": tag, "html_url": "https://example.invalid", "assets": [
        {"name": f"ArkHarness-{tag}-update.json", "browser_download_url": (folder / "update.json").as_uri()},
        {"name": f"ArkHarness-{tag}-update.zip", "browser_download_url": (folder / "update.zip").as_uri()},
    ]}


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and p.relative_to(root).parts[0] not in {"update", "logs"}}


def main():
    old = {"harness/a.py": b"old a", "tools/x.py": b"same", "resource/pipeline/old.json": b"{}"}
    new = {"harness/a.py": b"new a", "tools/x.py": b"same", "resource/image/new.png": b"png"}
    with tempfile.TemporaryDirectory() as temp:
        root, site = Path(temp) / "ArkHarness", Path(temp) / "site"
        root.mkdir()
        site.mkdir()
        install(root, old)
        (root / "runtime").mkdir()
        (root / "runtime/python.exe").write_bytes(b"base")
        before = snapshot(root)
        names = layout(root)
        with patch.multiple(bootstrap, **names), \
                patch.multiple(updater, **{k: v for k, v in names.items() if k != "ROOT" and k != "ROLLBACK"}):
            release = publish(site, "v0.2.1", new)
            staged = updater.stage(release)
            assert staged["version"] == "0.2.1"
            pending = sorted(p.relative_to(root / "update/pending/files").as_posix()
                             for p in (root / "update/pending/files").rglob("*") if p.is_file())
            assert pending == ["harness/a.py", "resource/image/new.png"], pending
            assert updater.stage(release) == staged  # already staged, nothing downloaded again

            assert bootstrap.apply()
            after = snapshot(root)
            assert after["harness/a.py"] == b"new a" and after["resource/image/new.png"] == b"png"
            assert "resource/pipeline/old.json" not in after and after["runtime/python.exe"] == b"base"
            assert json.loads(after["version.json"])["version"] == "0.2.1"
            assert not (root / "update/pending").exists()

            assert bootstrap.restore()
            assert snapshot(root) == before

            # A different runtime/model base needs the full package.
            assert updater.stage(publish(site, "v0.3.0", new, base="b2")) is None
            # A patch may not touch base files or escape the install folder.
            for bad in ("runtime/python.exe", "../evil.py", "tools/bootstrap.py", "C:/evil.py"):
                try:
                    updater.stage(publish(site, "v0.2.2", {**new, bad: b"x"}))
                except ValueError:
                    pass
                else:
                    raise AssertionError(bad)
            # A tampered staged file is discarded instead of installed.
            updater.stage(release)
            (root / "update/pending/files/harness/a.py").write_bytes(b"tampered")
            assert not bootstrap.apply() and snapshot(root) == before

            # The launcher crashing right after an update rolls it back and starts the old version.
            updater.stage(release)
            calls = []

            def launcher(*_args, **_kwargs):
                calls.append(json.loads((root / "version.json").read_text(encoding="utf-8"))["version"])
                return 1 if len(calls) == 1 else 0

            with patch.object(bootstrap.subprocess, "call", launcher):
                assert bootstrap.main() == 0
            assert calls == ["0.2.1", "0.2.0"] and snapshot(root) == before

            # RESTART re-enters the loop and installs what was staged meanwhile.
            calls.clear()

            def restart(*_args, **_kwargs):
                calls.append(json.loads((root / "version.json").read_text(encoding="utf-8"))["version"])
                if len(calls) == 1:
                    updater.stage(release)
                    return bootstrap.RESTART
                return 0

            with patch.object(bootstrap.subprocess, "call", restart):
                assert bootstrap.main() == 0
            assert calls == ["0.2.0", "0.2.1"]
        # A source checkout has no version.json and never stages anything.
        with patch.object(updater, "VERSION", Path(temp) / "missing.json"):
            assert updater.stage(release) is None
    print("Hot update stage, apply, rollback and restart passed")


if __name__ == "__main__":
    main()
