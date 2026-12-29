"""Atomic JSON persistence for user settings and QR generation history."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import tempfile
import threading
from typing import Any

from pdf_drive_qr.core.workflow import MAX_HISTORY, upsert_history
from pdf_drive_qr.services.paths import (
    app_data_dir,
    default_output_dir,
    history_file_path,
    settings_file_path,
)

VALID_THEMES = ("light", "dark", "system")
VALID_EC = ("M", "Q", "H")


@dataclass
class AppSettings:
    theme: str = "light"
    output_dir: str = ""
    last_folder_id: str = "root"
    last_folder_name: str = "Мій диск"
    show_caption: bool = True
    error_correction: str = "H"
    save_svg_alongside: bool = False
    legacy_token_migrated: bool = False

    def normalized(self) -> AppSettings:
        out_dir = self.output_dir.strip() if isinstance(self.output_dir, str) else ""
        if not out_dir:
            out_dir = str(default_output_dir())
        theme = self.theme if self.theme in VALID_THEMES else "light"
        ec = self.error_correction if self.error_correction in VALID_EC else "H"
        folder_id = (
            self.last_folder_id.strip()
            if isinstance(self.last_folder_id, str) and self.last_folder_id.strip()
            else "root"
        )
        folder_name = (
            self.last_folder_name.strip()
            if isinstance(self.last_folder_name, str) and self.last_folder_name.strip()
            else "Мій диск"
        )
        return AppSettings(
            theme=theme,
            output_dir=out_dir,
            last_folder_id=folder_id,
            last_folder_name=folder_name,
            show_caption=bool(self.show_caption),
            error_correction=ec,
            save_svg_alongside=bool(self.save_svg_alongside),
            legacy_token_migrated=bool(self.legacy_token_migrated),
        )


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _safe_read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        backup = path.with_suffix(path.suffix + ".corrupt")
        try:
            os.replace(path, backup)
        except OSError:
            pass
        return default


def _is_valid_history_record(item: Any) -> bool:
    return (
        isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and bool(item["id"].strip())
        and isinstance(item.get("url"), str)
        and bool(item["url"].strip())
        and isinstance(item.get("title"), str)
        and bool(item["title"].strip())
    )


class LocalStorage:
    """Thread-safe atomic storage with in-memory cache for settings and QR history."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self._data_dir = data_dir or app_data_dir()
        self._lock = threading.RLock()
        self._settings_path = settings_file_path(self._data_dir)
        self._history_path = history_file_path(self._data_dir)
        self._settings_cache: AppSettings | None = None
        self._history_cache: list[dict[str, Any]] | None = None

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    def load_settings(self) -> AppSettings:
        with self._lock:
            if self._settings_cache is not None:
                return self._settings_cache
            raw = _safe_read_json(self._settings_path, {})
            if not isinstance(raw, dict):
                raw = {}
            valid_fields = set(AppSettings.__dataclass_fields__.keys())
            filtered = {k: v for k, v in raw.items() if k in valid_fields}
            self._settings_cache = AppSettings(**filtered).normalized()
            return self._settings_cache

    def save_settings(self, settings: AppSettings) -> AppSettings:
        with self._lock:
            normalized = settings.normalized()
            _atomic_write_json(self._settings_path, asdict(normalized))
            self._settings_cache = normalized
            return normalized

    def update_settings(self, **changes: Any) -> AppSettings:
        with self._lock:
            current = asdict(self.load_settings())
            for key, value in changes.items():
                if key in current:
                    current[key] = value
            return self.save_settings(AppSettings(**current))

    def load_history(self) -> list[dict[str, Any]]:
        with self._lock:
            if self._history_cache is not None:
                return [dict(item) for item in self._history_cache]
            raw = _safe_read_json(self._history_path, [])
            if not isinstance(raw, list):
                self._history_cache = []
                return []
            valid = [dict(item) for item in raw if _is_valid_history_record(item)][:MAX_HISTORY]
            self._history_cache = valid
            return [dict(item) for item in valid]

    def add_history(self, record: dict[str, Any], max_items: int = MAX_HISTORY) -> list[dict[str, Any]]:
        with self._lock:
            items = self.load_history()
            updated = upsert_history(items, record, max_items=max_items)
            _atomic_write_json(self._history_path, updated)
            self._history_cache = updated
            return [dict(item) for item in updated]

    def delete_history(self, record_id: str) -> list[dict[str, Any]]:
        with self._lock:
            items = self.load_history()
            updated = [item for item in items if item.get("id") != record_id]
            _atomic_write_json(self._history_path, updated)
            self._history_cache = updated
            return [dict(item) for item in updated]

    def clear_history(self) -> list[dict[str, Any]]:
        with self._lock:
            _atomic_write_json(self._history_path, [])
            self._history_cache = []
            return []
