"""Copy the files of a published GitHub release to CNB. The CNB release stays a draft until every file is there."""

import argparse
import http.client
import json
import os
import subprocess
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

API = "https://api.cnb.cool"
REPO = "harcochen/ArkHarness"


def call(method, url, token, body=None):
    request = Request(url, method=method, data=None if body is None else json.dumps(body).encode(), headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.cnb.api+json",
        "Content-Type": "application/json"})
    with urlopen(request, timeout=60) as response:
        data = response.read()
    return json.loads(data) if data.strip() else None


def put(url, path):
    """Stream one file to a presigned URL. The account token must not be sent there."""
    parts = urlsplit(url)
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    connection = kind(parts.netloc, timeout=600)
    try:
        with path.open("rb") as stream:
            connection.request("PUT", f"{parts.path}?{parts.query}", body=stream,
                               headers={"Content-Length": str(path.stat().st_size)})
            response = connection.getresponse()
            detail = response.read(500)
        if response.status >= 300:
            raise RuntimeError(f"Upload of {path.name} failed: {response.status} {detail!r}")
    finally:
        connection.close()


def make_latest(tag):
    """Follow GitHub's Latest selection, regardless of the order in which releases finish uploading."""
    repo = os.environ["GITHUB_REPOSITORY"]
    latest = subprocess.check_output(
        ["gh", "api", f"repos/{repo}/releases/latest", "--jq", ".tag_name"], text=True).strip()
    if not latest:
        raise RuntimeError("GitHub returned no latest release tag")
    print(f"GitHub Latest: {latest}; mirroring {tag}", flush=True)
    return "true" if tag == latest else "false"


def is_prerelease(tag):
    """A pre-release copied without its mark would be offered to everyone."""
    return json.loads(subprocess.check_output(
        ["gh", "release", "view", tag, "--repo", os.environ["GITHUB_REPOSITORY"], "--json", "isPrerelease"]))["isPrerelease"]


def mirror(tag, files, notes, token, api=API):
    base = f"{api}/{REPO}/-/releases"
    prerelease = is_prerelease(tag)
    release = next((r for r in call("GET", base, token) or () if r["tag_name"] == tag), None)
    if release is None:
        release = call("POST", base, token, {"tag_name": tag, "target_commitish": "main", "name": f"ArkHarness {tag}",
                                             "body": notes, "draft": True, "prerelease": prerelease})
    url = f"{base}/{release['id']}"
    for path in files:
        size = path.stat().st_size
        slot = call("POST", f"{url}/asset-upload-url", token, {"asset_name": path.name, "size": size, "overwrite": True})
        put(slot["upload_url"], path)
        call("POST", urljoin(api, slot["verify_url"]), token)
        print(f"{path.name}  {size}", flush=True)
    stored = {asset["name"]: asset["size"] for asset in call("GET", url, token)["assets"]}
    missing = [path.name for path in files if stored.get(path.name) != path.stat().st_size]
    if missing:
        raise RuntimeError(f"Missing or incomplete on CNB: {missing}")
    call("PATCH", url, token, {"name": f"ArkHarness {tag}", "body": notes, "draft": False, "prerelease": prerelease,
                               "make_latest": make_latest(tag)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("folder", type=Path, help="Files of the GitHub release")
    parser.add_argument("--notes", type=Path, required=True)
    args = parser.parse_args()
    files = sorted(path for path in args.folder.iterdir() if path.is_file())
    if not files:
        raise SystemExit(f"No files in {args.folder}")
    mirror(args.tag, files, args.notes.read_text(encoding="utf-8"), os.environ["CNB_TOKEN"])


if __name__ == "__main__":
    main()
