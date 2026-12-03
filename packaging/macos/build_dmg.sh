#!/usr/bin/env bash
# Build "U1 Farm.app" and a disk image holding it. Run on macOS, from the
# repository root, with the package and PyInstaller installed:
#
#   packaging/macos/build_dmg.sh 0.2.0 u1farm-0.2.0-macos-arm64
#
# Leaves build/macos/dist/U1 Farm.app and <name>.dmg in the current folder.
# The app is ad-hoc signed only (no Apple Developer ID), so the first launch
# needs "Open Anyway" in System Settings → Privacy & Security.
set -euo pipefail

version="$1"
name="$2"
root="$PWD"
work="$root/build/macos"
app="$work/dist/U1 Farm.app"

rm -rf "$work" "$name.dmg"
mkdir -p "$work"

echo "== Icon"
iconset="$work/U1Farm.iconset"
mkdir "$iconset"
for size in 16 32 128 256 512; do
  sips -z "$size" "$size" packaging/macos/icon-1024.png --out "$iconset/icon_${size}x${size}.png" > /dev/null
  double=$((size * 2))
  sips -z "$double" "$double" packaging/macos/icon-1024.png --out "$iconset/icon_${size}x${size}@2x.png" > /dev/null
done
iconutil -c icns "$iconset" -o "$work/U1Farm.icns"

echo "== App"
pyinstaller --noconfirm --clean --windowed --name "U1 Farm" \
  --icon "$work/U1Farm.icns" \
  --osx-bundle-identifier io.github.kbaker827.u1farm \
  --add-data "$root/u1farm/static:u1farm/static" \
  --collect-submodules uvicorn --collect-submodules websockets \
  --distpath "$work/dist" --workpath "$work/pyinstaller" --specpath "$work" \
  "$root/packaging/macos/app_launcher.py"

# The bundle's main executable is a small script that starts the farm in the
# background and exits, so opening the app again runs it again (see launcher.sh)
cp "$root/packaging/macos/launcher.sh" "$app/Contents/MacOS/launcher"
chmod +x "$app/Contents/MacOS/launcher"

plist="$app/Contents/Info.plist"
plutil -replace CFBundleExecutable -string "launcher" "$plist"
plutil -replace CFBundleShortVersionString -string "$version" "$plist"
plutil -replace CFBundleVersion -string "$version" "$plist"
plutil -replace CFBundleDisplayName -string "U1 Farm" "$plist"
# A background app: no Dock icon or menu bar; the dashboard is the window
plutil -replace LSUIElement -bool true "$plist"
# Keep polling printers on time when no window is showing
plutil -replace NSAppSleepDisabled -bool true "$plist"
plutil -replace LSMinimumSystemVersion -string "11.0" "$plist"
plutil -replace NSHumanReadableCopyright -string "MIT licence. Not affiliated with Snapmaker." "$plist"
# Editing Info.plist breaks the signature PyInstaller made: sign again (ad hoc)
codesign --force --deep --sign - "$app"
codesign --verify --deep --strict "$app"

echo "== Disk image"
stage="$work/dmg"
mkdir "$stage"
ditto "$app" "$stage/U1 Farm.app"
ln -s /Applications "$stage/Applications"
cp "$root/packaging/macos/READ ME.txt" "$stage/"
# hdiutil sometimes fails with "Resource busy" on CI machines: try again
for attempt in 1 2 3; do
  if hdiutil create -volname "U1 Farm $version" -srcfolder "$stage" -fs HFS+ -format UDZO -ov "$name.dmg"; then
    break
  fi
  if [ "$attempt" = 3 ]; then exit 1; fi
  sleep 5
done
hdiutil verify "$name.dmg"
