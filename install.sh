#!/bin/sh
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
APP_ID="io.github.nuralink.App"

PREFIX_DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
INSTALL_DIR="$PREFIX_DATA/nuralink"
BIN_DIR="$HOME/.local/bin"
APPS_DIR="$PREFIX_DATA/applications"
ICON_DIR="$PREFIX_DATA/icons/hicolor/scalable/apps"
PIXMAP_DIR="$PREFIX_DATA/pixmaps"

echo "Installing NuraLink to $INSTALL_DIR ..."

mkdir -p "$INSTALL_DIR" "$BIN_DIR" "$APPS_DIR" "$ICON_DIR" "$PIXMAP_DIR"

# Copy Python source tree cleanly
rm -rf "$INSTALL_DIR/src"
cp -R "$SCRIPT_DIR/src" "$INSTALL_DIR/src"
find "$INSTALL_DIR/src" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true

# Create executable launcher in ~/.local/bin/nuralink
cat > "$BIN_DIR/nuralink" << 'EOF'
#!/bin/sh
set -eu
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
export PYTHONPATH="$DATA_HOME/nuralink/src${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m nuralink.main "$@"
EOF
chmod +x "$BIN_DIR/nuralink"

# Install SVG icon in both hicolor theme and pixmaps
cp "$SCRIPT_DIR/data/$APP_ID.svg" "$ICON_DIR/$APP_ID.svg"
cp "$SCRIPT_DIR/data/$APP_ID.svg" "$PIXMAP_DIR/$APP_ID.svg"

# Install desktop entry with absolute Icon path so GNOME Shell renders it immediately
sed "s|^Icon=.*|Icon=$ICON_DIR/$APP_ID.svg|" "$SCRIPT_DIR/data/$APP_ID.desktop" > "$APPS_DIR/$APP_ID.desktop"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi
if command -v gtk4-update-icon-cache >/dev/null 2>&1; then
    gtk4-update-icon-cache -f -t "$PREFIX_DATA/icons/hicolor" >/dev/null 2>&1 || true
elif command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "$PREFIX_DATA/icons/hicolor" >/dev/null 2>&1 || true
fi

echo "NuraLink installed successfully."
echo "Make sure $BIN_DIR is in your PATH, then launch 'nuralink' or find NuraLink in GNOME Activities."
