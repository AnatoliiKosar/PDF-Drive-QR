#!/usr/bin/env python3
"""Entry point for PDF Drive QR (keeps `python3 pdf_to_drive_qr_ui.py` working)."""

from __future__ import annotations

from pathlib import Path
import sys

_SRC_DIR = Path(__file__).resolve().parent / "src"
if _SRC_DIR.is_dir() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from pdf_drive_qr.main import main

if __name__ == "__main__":
    raise SystemExit(main())
