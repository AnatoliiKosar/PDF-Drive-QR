"""Cross-platform and PyInstaller-safe path resolution.

Never writes mutable files (token.json, settings.json, history.json) inside the
.app bundle. User data lives in the OS application support directory with strict
0600 permissions on OAuth tokens and unique mkstemp temp files for atomic writes.
"""

from __future__ import annotations

import os
from pathlib import Path
import platform
import sys
import tempfile

APP_NAME = "PDF Drive QR"


def project_root() -> Path:
    """Return the project root (or executable parent when frozen)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


def bundle_dir() -> Path:
    """Return the PyInstaller _MEIPASS directory if frozen, else project root."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return project_root()


def ui_assets_dir() -> Path:
    """Return directory containing index.html, tokens.css, styles.css, app.js."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "pdf_drive_qr" / "ui"
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent.parent / "ui"


def app_data_dir(create: bool = True) -> Path:
    """Return writable per-user application data directory."""
    override = os.environ.get("PDF_DRIVE_QR_DATA_DIR")
    if override:
        path = Path(override).expanduser().resolve()
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    system = platform.system()
    if system == "Darwin":
        base = Path.home() / "Library" / "Application Support" / APP_NAME
    elif system == "Windows":
        appdata = os.environ.get("APPDATA")
        base = (Path(appdata) if appdata else Path.home() / "AppData" / "Roaming") / APP_NAME
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = (Path(xdg) if xdg else Path.home() / ".local" / "share") / "pdf-drive-qr"
    if create:
        base.mkdir(parents=True, exist_ok=True)
    return base


def default_output_dir() -> Path:
    """Return default directory for saving generated QR files."""
    override = os.environ.get("PDF_DRIVE_QR_OUTPUT_DIR")
    if override:
        return Path(override).expanduser()
    desktop = Path.home() / "Desktop"
    try:
        if desktop.exists():
            return desktop
    except OSError:
        pass
    return Path.home()


def token_file_path(data_dir: Path | None = None) -> Path:
    return (data_dir or app_data_dir()) / "token.json"


def settings_file_path(data_dir: Path | None = None) -> Path:
    return (data_dir or app_data_dir()) / "settings.json"


def history_file_path(data_dir: Path | None = None) -> Path:
    return (data_dir or app_data_dir()) / "history.json"


def find_credentials_file(
    data_dir: Path | None = None,
    extra_dirs: tuple[Path, ...] = (),
) -> Path | None:
    """Locate credentials.json without ever creating or logging its contents."""
    candidates: list[Path] = [
        (data_dir or app_data_dir(create=False)) / "credentials.json",
        *[(d / "credentials.json") for d in extra_dirs],
        project_root() / "credentials.json",
        bundle_dir() / "credentials.json",
    ]
    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            if resolved.is_file():
                return resolved
        except OSError:
            continue
    return None


def write_secret_file_atomic(path: Path, content: str) -> None:
    """Atomically write a sensitive file (like token.json) with 0600 permissions.

    Uses ``tempfile.mkstemp`` (which creates with mode 0600 and O_EXCL) so
    concurrent writes never collide and secrets are never world-readable.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def migrate_legacy_token_if_needed(
    data_dir: Path | None = None,
    legacy_dir: Path | None = None,
    already_migrated: bool = False,
) -> bool:
    """Copy a legacy project-dir token.json into app_data_dir once atomically with 0600 mode.

    Returns True if a migration occurred or was previously completed so an
    explicit user Disconnect will not be undone on next launch.
    """
    if already_migrated:
        return True
    target = token_file_path(data_dir)
    if target.exists():
        return True
    legacy = (legacy_dir or project_root()) / "token.json"
    try:
        if not legacy.is_file():
            return False
        raw = legacy.read_text(encoding="utf-8")
        write_secret_file_atomic(target, raw)
        return True
    except OSError:
        return False
