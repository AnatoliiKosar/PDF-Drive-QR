"""Tests for PyInstaller-safe path resolution and atomic JSON storage."""

from __future__ import annotations

import os
from pathlib import Path
import stat

from pdf_drive_qr.services.paths import (
    migrate_legacy_token_if_needed,
    token_file_path,
    write_secret_file_atomic,
)
from pdf_drive_qr.services.storage import LocalStorage


def test_settings_and_history_persist_across_restarts(tmp_path: Path) -> None:
    store1 = LocalStorage(data_dir=tmp_path)
    store1.update_settings(
        theme="dark",
        output_dir=str(tmp_path / "exports"),
        last_folder_id="fld-9",
        last_folder_name="Архів",
        show_caption=False,
        error_correction="Q",
        save_svg_alongside=True,
    )
    store1.add_history({"id": "rec-1", "kind": "pdf", "title": "A.pdf", "url": "https://a.com"})
    store1.add_history({"id": "rec-2", "kind": "link", "title": "B", "url": "https://b.com"})

    # Simulate fresh restart reading from disk
    store2 = LocalStorage(data_dir=tmp_path)
    s = store2.load_settings()
    assert s.theme == "dark"
    assert s.last_folder_id == "fld-9"
    assert s.last_folder_name == "Архів"
    assert s.show_caption is False
    assert s.error_correction == "Q"
    assert s.save_svg_alongside is True

    h = store2.load_history()
    assert [item["id"] for item in h] == ["rec-2", "rec-1"]


def test_corrupt_json_is_backed_up_and_recovered(tmp_path: Path) -> None:
    (tmp_path / "settings.json").write_text("{corrupt json", encoding="utf-8")
    (tmp_path / "history.json").write_text("not-a-list", encoding="utf-8")

    store = LocalStorage(data_dir=tmp_path)
    s = store.load_settings()
    assert s.theme == "light"
    assert (tmp_path / "settings.json.corrupt").exists()
    assert store.load_history() == []


def test_legacy_token_migrates_once_with_0600_and_never_resurrects_after_disconnect(tmp_path: Path) -> None:
    data_dir = tmp_path / "app_data"
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    (legacy_dir / "token.json").write_text('{"token":"demo"}', encoding="utf-8")

    migrated = migrate_legacy_token_if_needed(
        data_dir=data_dir, legacy_dir=legacy_dir, already_migrated=False
    )
    assert migrated is True
    target = token_file_path(data_dir)
    assert target.is_file()
    mode = stat.S_IMODE(os.stat(target).st_mode)
    assert mode == 0o600

    # User signs out -> token deleted from app_data; already_migrated=True stops resurrection
    target.unlink()
    migrate_legacy_token_if_needed(
        data_dir=data_dir, legacy_dir=legacy_dir, already_migrated=True
    )
    assert not target.exists()


def test_write_secret_file_atomic_sets_0600(tmp_path: Path) -> None:
    secret = tmp_path / "token.json"
    write_secret_file_atomic(secret, '{"access_token":"xyz"}')
    assert secret.read_text(encoding="utf-8") == '{"access_token":"xyz"}'
    assert stat.S_IMODE(os.stat(secret).st_mode) == 0o600
