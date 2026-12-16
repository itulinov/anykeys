#!/bin/bash
set -eu
for tool in podman uwsm-app gtk-launch quickshell omarchy-menu grim tesseract magick; do
    command -v "$tool" >/dev/null || { echo "UNAVAILABLE $tool"; exit 77; }
done
exec bash "$(dirname "$0")/session.sh" "$1" "$2" omarchy
