"""OS-specific clipboard, Finder/Explorer reveal, and browser/viewer actions."""

from __future__ import annotations

import os
from pathlib import Path
import platform
import subprocess
import webbrowser

IS_MAC = platform.system() == "Darwin"
IS_WIN = platform.system() == "Windows"


def copy_text_to_clipboard(text: str) -> bool:
    """Copy plain UTF-8 text to the OS clipboard."""
    if not isinstance(text, str) or not text:
        return False
    if IS_MAC:
        try:
            from AppKit import NSPasteboard, NSPasteboardTypeString

            pb = NSPasteboard.generalPasteboard()
            pb.clearContents()
            return bool(pb.setString_forType_(text, NSPasteboardTypeString))
        except Exception:
            proc = subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=False)
            return proc.returncode == 0
    if IS_WIN:
        proc = subprocess.run(["clip"], input=text.encode("utf-16-le"), check=False)
        return proc.returncode == 0
    for cmd in (["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
        try:
            proc = subprocess.run(cmd, input=text.encode("utf-8"), check=False)
            if proc.returncode == 0:
                return True
        except FileNotFoundError:
            continue
    return False


def copy_png_to_clipboard(png_bytes: bytes) -> bool:
    """Copy PNG image bytes directly to the OS clipboard (macOS native NSPasteboard)."""
    if not png_bytes:
        return False
    if IS_MAC:
        try:
            from AppKit import NSPasteboard, NSPasteboardTypePNG
            from Foundation import NSData

            pb = NSPasteboard.generalPasteboard()
            pb.clearContents()
            ns_data = NSData.dataWithBytes_length_(png_bytes, len(png_bytes))
            return bool(pb.setData_forType_(ns_data, NSPasteboardTypePNG))
        except Exception:
            return False
    return False


def open_path(path: Path) -> bool:
    """Open a resolved local file with the OS default application."""
    resolved = path.resolve()
    if not resolved.is_file():
        return False
    if IS_MAC:
        return subprocess.run(["open", "--", str(resolved)], check=False).returncode == 0
    if IS_WIN:
        os.startfile(str(resolved))  # type: ignore[attr-defined]
        return True
    return subprocess.run(["xdg-open", str(resolved)], check=False).returncode == 0


def reveal_in_file_manager(path: Path) -> bool:
    """Reveal a resolved file in macOS Finder / Windows Explorer / Linux file manager."""
    resolved = path.resolve()
    if not resolved.is_file():
        return False
    if IS_MAC:
        return subprocess.run(["open", "-R", "--", str(resolved)], check=False).returncode == 0
    if IS_WIN:
        return subprocess.run(["explorer", f"/select,{resolved}"], check=False).returncode == 0
    return subprocess.run(["xdg-open", str(resolved.parent)], check=False).returncode == 0


def open_external_url(url: str) -> bool:
    """Open an http(s) URL in the user's default browser."""
    cleaned = url.strip()
    if not cleaned.lower().startswith(("https://", "http://")):
        return False
    return bool(webbrowser.open(cleaned))
