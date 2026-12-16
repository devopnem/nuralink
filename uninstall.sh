#!/bin/sh
set -eu

APP_ID="io.github.nuralink.App"
PREFIX_DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
INSTALL_DIR="$PREFIX_DATA/nuralink"
BIN_FILE="$HOME/.local/bin/nuralink"
DESKTOP_FILE="$PREFIX_DATA/applications/$APP_ID.desktop"
ICON_FILE="$PREFIX_DATA/icons/hicolor/scalable/apps/$APP_ID.svg"
PIXMAP_FILE="$PREFIX_DATA/pixmaps/$APP_ID.svg"

echo "Removing NuraLink from $HOME/.local ..."

rm -rf "$INSTALL_DIR"
rm -f "$BIN_FILE" "$DESKTOP_FILE" "$ICON_FILE" "$PIXMAP_FILE"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$PREFIX_DATA/applications" >/dev/null 2>&1 || true
fi
if command -v gtk4-update-icon-cache >/dev/null 2>&1; then
    gtk4-update-icon-cache -f -t "$PREFIX_DATA/icons/hicolor" >/dev/null 2>&1 || true
elif command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "$PREFIX_DATA/icons/hicolor" >/dev/null 2>&1 || true
fi

echo "NuraLink removed. User config (~/.config/nuralink) and cache (~/.cache/nuralink) were preserved."
