#!/bin/bash
# Збирає "Pixel Backup.app" у dist/. Потрібні: macOS 11+, Xcode Command Line Tools (swiftc), python3.
# Шрифти Gilroy не входять у репозиторій (ліцензія): якщо покласти їх у assets/, програма їх підхопить,
# інакше використовується системний шрифт.
set -euo pipefail
cd "$(dirname "$0")"
APP="dist/Pixel Backup.app"; C="$APP/Contents"; R="$C/Resources"
rm -rf "$APP"; mkdir -p "$C/MacOS" "$R/assets"
cp src/*.py src/*.html src/*.sh "$R/"
chmod +x "$R/start_server.sh" "$R/thermal_log.sh"
cp assets/* "$R/assets/" 2>/dev/null || true
cp src/Info.plist "$C/Info.plist"
ARCH=$(uname -m)
swiftc -O -target "$ARCH-apple-macos11" -o "$C/MacOS/PixelBackup" src/app.swift
swiftc -O -target "$ARCH-apple-macos11" -o "$R/frame" src/frame.swift
# іконка з логотипу
T=$(mktemp -d)/icon.iconset; mkdir -p "$T"
for s in 16 32 128 256 512; do
  sips -z $s $s assets/logo.png --out "$T/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) assets/logo.png --out "$T/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$T" -o "$R/icon.icns"
# підпис: власний сертифікат, якщо є (PB_SIGN="Назва"), інакше ad-hoc
codesign --force --deep -s "${PB_SIGN:--}" "$APP"
echo "Готово: $APP"
