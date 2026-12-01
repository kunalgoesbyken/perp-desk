#!/usr/bin/env bash
set -euo pipefail
LIGHTER_GO_COMMIT="${LIGHTER_GO_COMMIT:-c2986f02a14e0689461655e5686ca911c7854ea2}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$ROOT/.build/lighter-go"
if [ ! -d "$WORK/.git" ]; then
  git clone --quiet https://github.com/elliottech/lighter-go "$WORK"
fi
git -C "$WORK" fetch --quiet origin
git -C "$WORK" checkout --quiet "$LIGHTER_GO_COMMIT"
(cd "$WORK" && CGO_ENABLED=1 CC=gcc go build -buildmode=c-shared -trimpath -o built.dll ./sharedlib)
TARGET="$(cd "$ROOT/api" && uv run python -c "import importlib.util, pathlib; print(pathlib.Path(importlib.util.find_spec('lighter').origin).parent / 'signers' / 'lighter-signer-windows-amd64.dll')")"
cp "$WORK/built.dll" "$TARGET"
echo "signer installed at $TARGET"
