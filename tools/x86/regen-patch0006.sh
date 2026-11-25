#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Regenerate xnu-patches/0006-linux64-x86-machine-layer.patch from the build tree: the diff, against the patched-but-not-x86 tree
# (xnu-src, which already carries patches 0001-0005), of every file apply-linux64-x86.py edits, checked to apply to xnu-src.
set -euo pipefail
ROOT="/home/deck/Documents/Default Project"
SRC="$ROOT/xnu-src"
TREE=/home/deck/xnulinux-build/xnu12377
APPLY=/home/deck/xnulinux-build/apply-linux64-x86.py
OUT="$ROOT/xnulinux/xnu-patches/0006-linux64-x86-machine-layer.patch"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/a" "$T/b" "$T/chk"
cp "$OUT" "$T/previous.patch" 2>/dev/null || true
FILES=$( (grep -oE 'edit\("[^"]+"' "$APPLY" | sed -E 's/edit\("//; s/"$//'; grep '^diff --git' "$T/previous.patch" 2>/dev/null | sed -E 's#diff --git a/(.*) b/.*#\1#') | sort -u)
CH=""
for f in $FILES; do
	[ -e "$TREE/$f" ] || continue
	cmp -s "$SRC/$f" "$TREE/$f" && continue
	mkdir -p "$T/a/$(dirname "$f")" "$T/b/$(dirname "$f")" "$T/chk/$(dirname "$f")"
	[ -e "$SRC/$f" ] && cp "$SRC/$f" "$T/a/$f" && cp "$SRC/$f" "$T/chk/$f"
	cp "$TREE/$f" "$T/b/$f"
	CH="$CH $f"
done
(cd "$T" && git diff --no-index a b | sed 's#a/a/#a/#g; s#b/b/#b/#g' > full.diff) || true
echo "files: $(echo $CH | wc -w)  hunks: $(grep -c '^@@' "$T/full.diff")"
(cd "$T/chk" && git init -q . && git apply --check ../full.diff) && echo "applies to pristine xnu-src"
cp "$T/full.diff" "$OUT"
wc -l "$OUT"
