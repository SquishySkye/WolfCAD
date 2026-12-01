#!/bin/sh
# Rust-Rechenkerne bauen und neben wolfcad/native/__init__.py legen (Runde 100).
# Aufruf aus beliebigem Ordner: native/build.sh   – ohne Rust (cargo) bleibt es beim numpy-Rückfall.
set -e
hier="$(cd "$(dirname "$0")" && pwd)"
if ! command -v cargo >/dev/null 2>&1; then
  echo "cargo fehlt – WolfCAD rechnet ohne Rust-Kerne (langsamer)" >&2
  exit 0
fi
nice -n 10 cargo build --release --manifest-path "$hier/Cargo.toml"
for datei in libwolfcad_native.so libwolfcad_native.dylib; do
  if [ -f "$hier/target/release/$datei" ]; then
    cp "$hier/target/release/$datei" "$hier/../wolfcad/native/$datei"
    echo "== Rust-Kerne: wolfcad/native/$datei"
  fi
done
