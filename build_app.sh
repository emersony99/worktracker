#!/bin/sh
set -eu

PROJECT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
APP_DIR="$PROJECT_DIR/dist/hourly.app"
CONTENTS_DIR="$APP_DIR/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"
VERSION=$(awk -F '"' '/^version = "/ { print $2; exit }' "$PROJECT_DIR/pyproject.toml")

if [ -z "$VERSION" ]; then
    echo "Could not read the project version from pyproject.toml" >&2
    exit 1
fi

rm -rf -- "$APP_DIR"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR"

cat > "$CONTENTS_DIR/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "https://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>hourly</string>
    <key>CFBundleIdentifier</key>
    <string>com.emersonyu.hourly</string>
    <key>CFBundleExecutable</key>
    <string>hourly</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>CFBundleShortVersionString</key>
    <string>$VERSION</string>
</dict>
</plist>
PLIST

# Unquoted heredoc: PROJECT_DIR is baked in at build time rather than derived
# from the bundle's own location, so the .app can be moved to /Applications.
cat > "$MACOS_DIR/hourly" <<LAUNCHER
#!/bin/sh
set -eu

cd "$PROJECT_DIR"
exec "$PROJECT_DIR/.venv/bin/python3" -m worktracker.appshell
LAUNCHER

chmod +x "$MACOS_DIR/hourly"

# Ad-hoc sign. This is not about Gatekeeper — it is about TCC. A bundle with no
# signature has no stable identity, so when it needs a protected folder
# (~/Desktop, ~/Documents, ~/Downloads) macOS denies it silently instead of
# prompting, and the app dies with "Operation not permitted" reading the venv.
# Signing gives it a cdhash TCC can attach a grant to, so the prompt appears.
# Running from a terminal masks this: the app inherits the terminal's grant.
if ! codesign --force --deep --sign - "$APP_DIR" 2>/dev/null; then
    echo "warning: ad-hoc signing failed; if the app dies on launch with" >&2
    echo "  'Operation not permitted', grant it Files and Folders access in" >&2
    echo "  System Settings > Privacy & Security, or move the project out of ~/Desktop." >&2
fi

echo "Built $APP_DIR"
