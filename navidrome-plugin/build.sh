#!/bin/sh
# Builds reckonerr.ndp, which goes into Navidrome's plugins folder. Needs Go and zip.
set -eu
cd "$(dirname "$0")"
GOOS=wasip1 GOARCH=wasm go build -trimpath -buildmode=c-shared -ldflags "-s -w" -o plugin.wasm .
rm -f reckonerr.ndp
zip -qjX reckonerr.ndp manifest.json plugin.wasm
rm plugin.wasm
