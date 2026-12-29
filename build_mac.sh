#!/bin/bash
# Збирає «PDF Drive QR.app» (v2, pywebview macOS WKWebView) з pdf_drive_qr.spec
set -euo pipefail
cd "$(dirname "$0")"

echo "▶ Перевіряю Python і залежності..."
python3 --version
python3 -m pip install --upgrade pyinstaller pywebview \
    google-api-python-client google-auth-oauthlib "qrcode[pil]" pillow

echo "▶ Запускаю перевірку конфігурації..."
python3 pdf_to_drive_qr_ui.py --check

# Використовуємо dist_app/ і build_app/, щоб не конфліктувати зі старими root-артефактами
OUT_DIST="dist_app"
OUT_WORK="build_app"

if [ -f credentials.json ]; then
    echo "▶ Знайдено credentials.json — буде вшито у бандл (.app)"
else
    echo "⚠ credentials.json не знайдено у корені проєкту — покладіть його в ~/Library/Application Support/PDF Drive QR/"
fi

echo "▶ Збираю PDF Drive QR.app (1–2 хв)..."
python3 -m PyInstaller --noconfirm --clean \
    --distpath "${OUT_DIST}" \
    --workpath "${OUT_WORK}" \
    pdf_drive_qr.spec

echo ""
echo "✅ Готово: $(pwd)/${OUT_DIST}/PDF Drive QR.app"
echo "   Перетягніть її у папку «Програми» (Applications)."
