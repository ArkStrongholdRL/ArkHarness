#!/bin/bash
# Standalone macOS build of the upstream AlphaArk simulator, independent of the Windows checkout.
set -eo pipefail
mode=${1:-build}
case "$mode" in build|sample) ;; *) echo "usage: bash alpha_rust_mac.sh [build|sample]" >&2; exit 2 ;; esac
root=${ALPHA_LAB:-"$HOME/ArkHarness-rust"}
rev=393a6cae23bc9e83455260c50568ac8325348459
repo=https://github.com/Archettto/alpha-ark
mkdir -p "$root"
cd "$root"
root=$PWD
if [ ! -e alpha-ark ]; then
    tmp=$(mktemp -d "$root/checkout.XXXXXXXX")
    git init -q "$tmp"
    git -C "$tmp" fetch --depth=1 "$repo.git" "$rev"
    git -C "$tmp" checkout -q --detach FETCH_HEAD
    mv "$tmp" alpha-ark
fi
cd alpha-ark
if [ ! -d .git ] || [ "$(git rev-parse HEAD)" != "$rev" ]; then
    echo "Unexpected checkout in $PWD. Set ALPHA_LAB to another directory." >&2
    exit 1
fi
git diff --exit-code HEAD -- engine env.sh scripts/fetch_upstream.sh data
rustc -vV
export CARGO_TARGET_DIR="$PWD/engine/target"
cargo build --locked --release --manifest-path engine/Cargo.toml --bin sh_env
bin="$CARGO_TARGET_DIR/release/sh_env"
file "$bin"
export SP_REPO="$PWD/third_party/Stronghold-Protocol" SH_MAP_FEAT=1
source ./env.sh
unset ECON_GEN_RS ECON_GEN_SCORER SH_DATA_DIR ECON_DATA_DIR
printf '%s\n' '{"op":"info"}' '{"op":"quit"}' | "$bin" serve 1 4 | tee "$root/info.jsonl"
grep -q '"op":"info"' "$root/info.jsonl"
grep -q '"version":"act3autochess@V3_1_1"' "$root/info.jsonl"
grep -q '"op":"quit"' "$root/info.jsonl"
if [ "$mode" = build ]; then exit 0; fi

# The upstream fetch script can reset an existing checkout. Use it only for a new one.
if [ ! -e "$SP_REPO" ]; then
    unset SP_URL
    bash scripts/fetch_upstream.sh
fi
source data/upstream.env
if [ "$(git -C "$SP_REPO" rev-parse HEAD)" != "$SP_COMMIT" ]; then
    echo "Unexpected Stronghold-Protocol revision in $SP_REPO" >&2
    exit 1
fi
git -C "$SP_REPO" apply --reverse --check "$PWD/data/sp-data.patch" "$PWD/data/sp-code.patch"
mkdir -p models
weight() {
    local name=$1 sha=$2 tmp
    if [ ! -e "models/$name" ]; then
        tmp=$(mktemp "models/download.XXXXXXXX")
        curl -fL --retry 2 "$repo/releases/download/v0.3.0/$name" -o "$tmp"
        printf '%s  %s\n' "$sha" "$tmp" | shasum -a 256 -c -
        mv "$tmp" "models/$name"
    fi
    printf '%s  %s\n' "$sha" "models/$name" | shasum -a 256 -c -
}
weight econ-v0.3.0 ada427681431824c859ba67b968232b29745b1d8f49114aec7ba2be34098b131
weight econ-v0.3.0.json b64b91aad4e715c2234b2abe6691124f7758ac757077980a92ee06dbd1fc7de6
export SH_ITEM_ROW=1 ECON_ITEM_DESTROY=0 ECON_NO_ITEM_SELL=1 ECON_OFFER_WAIT=1
export ECON_OFFER_FEAT=1 ECON_MERGE_FEAT=1 SH_COCOON_FIX=1 SH_NO_AUTOSELL=1
export SH_DEV_FIXES=all SH_OFFER_LOCK=1 SH_LIVE_LAYERS=all SH_REAL_FIXES=all
"$bin" serve 1 4 > "$root/sample.jsonl" <<'JSON'
{"op":"states","n":1,"seed0":9700000,"net":"models/econ-v0.3.0","pn":1,"boss":"none","greedy":true,"diy":true,"real":true,"gen":false}
{"op":"quit"}
JSON
grep -v '"state":' "$root/sample.jsonl"
grep -q '"state":' "$root/sample.jsonl"
grep '"op":"states"' "$root/sample.jsonl" | grep '"done":true' | grep -q '"n":1[,}]'
echo "Saved $root/sample.jsonl"
