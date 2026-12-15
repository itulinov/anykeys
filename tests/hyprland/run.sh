#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
export CARGO_TARGET_DIR="$(realpath -m "${CARGO_TARGET_DIR:-target}")"
runtime=$(mktemp -d)
trap 'rm -rf -- "$runtime"' EXIT
export XDG_RUNTIME_DIR="$runtime"
cargo test -p anykeys-hyprland
make -C crates/anykeys-hyprland test TARGET="$CARGO_TARGET_DIR/release"
cargo build -p anykeys-hyprland
python3 tests/hyprland/daemon.py
