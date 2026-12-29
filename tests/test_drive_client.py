"""Tests for thread-safe GoogleDriveClient: pagination, upload progress, cancel, errors."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
from typing import Any

import pytest

from pdf_drive_qr.services.drive_client import (
    DriveCancelledError,
    DriveError,
    GoogleDriveClient,
    translate_drive_error,
)


class _FakeStatus:
    def __init__(self, frac: float) -> None:
        self._frac = frac

    def progress(self) -> float:
        return self._frac


class _FakeRequest:
    def __init__(self, result: Any = None, chunks: list[tuple[Any, Any]] | None = None) -> None:
        self._result = result
        self._chunks = list(chunks or [])

    def execute(self) -> Any:
        return self._result

    def next_chunk(self) -> tuple[Any, Any]:
        return self._chunks.pop(0)


class _FakeService:
    """Isolated per-call fake Drive service to prove thread-local isolation."""

    created_instances = 0
    created_lock = threading.Lock()
    deleted_ids: list[str] = []
    last_list_queries: list[str] = []
    permissions_calls: list[tuple[str, dict[str, Any]]] = []

    def __init__(self, fail_chunks_after: int | None = None) -> None:
        with _FakeService.created_lock:
            _FakeService.created_instances += 1
        self._fail_chunks_after = fail_chunks_after

    def files(self) -> Any:
        outer = self

        class _Files:
            def list(self, **kwargs: Any) -> _FakeRequest:
                _FakeService.last_list_queries.append(kwargs.get("q", ""))
                token = kwargs.get("pageToken")
                if token is None:
                    return _FakeRequest(
                        {
                            "nextPageToken": "page-2",
                            "files": [{"id": f"f-{i}", "name": f"Folder {i}", "parents": ["root"]} for i in range(100)],
                        }
                    )
                return _FakeRequest(
                    {
                        "files": [{"id": f"f-{i}", "name": f"Folder {i}", "parents": ["root"]} for i in range(100, 115)],
                    }
                )

            def create(self, **kwargs: Any) -> _FakeRequest:
                if "media_body" in kwargs:
                    return _FakeRequest(
                        chunks=[
                            (_FakeStatus(0.25), None),
                            (_FakeStatus(0.75), None),
                            (_FakeStatus(1.0), {"id": "drv-file-99", "name": kwargs["body"]["name"]}),
                        ]
                    )
                return _FakeRequest({"id": "fld-new", "name": kwargs["body"]["name"]})

            def delete(self, fileId: str) -> _FakeRequest:  # noqa: N803
                _FakeService.deleted_ids.append(fileId)
                return _FakeRequest({})

        return _Files()

    def permissions(self) -> Any:
        class _Perms:
            def create(self, fileId: str, body: dict[str, Any]) -> _FakeRequest:  # noqa: N803
                _FakeService.permissions_calls.append((fileId, body))
                return _FakeRequest({"id": "anyoneWithLink"})

        return _Perms()


def test_list_folders_paginates_past_100_and_escapes_quotes(tmp_path: Path) -> None:
    _FakeService.last_list_queries.clear()
    client = GoogleDriveClient(data_dir=tmp_path, service_factory=lambda _c: _FakeService())
    client.attach_credentials_for_test(object(), "user@test.com")

    folders = client.list_folders(parent_id="root")
    assert len(folders) == 115

    client.list_folders(parent_id="root", search_query="O'Brien \\ 2026")
    assert "O\\'Brien \\\\ 2026" in _FakeService.last_list_queries[-1]


def test_concurrent_calls_build_isolated_service_instances(tmp_path: Path) -> None:
    _FakeService.created_instances = 0
    client = GoogleDriveClient(data_dir=tmp_path, service_factory=lambda _c: _FakeService())
    client.attach_credentials_for_test(object(), "user@test.com")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: len(client.list_folders("root")), range(8)))

    assert all(count == 115 for count in results)
    # One fresh service per call — never sharing httplib2 across threads!
    assert _FakeService.created_instances == 8


def test_resumable_upload_reports_monotonic_progress_and_shares(tmp_path: Path) -> None:
    _FakeService.permissions_calls.clear()
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\nhello")

    client = GoogleDriveClient(data_dir=tmp_path, service_factory=lambda _c: _FakeService())
    client.attach_credentials_for_test(object(), "user@test.com")

    seen_pct: list[int] = []
    res = client.upload_pdf(pdf, folder_id="fld-7", progress_cb=lambda p, _t: seen_pct.append(p))

    assert res.file_id == "drv-file-99"
    assert res.share_url == "https://drive.google.com/file/d/drv-file-99/view?usp=sharing"
    assert seen_pct == sorted(seen_pct)
    assert seen_pct[0] >= 5 and seen_pct[-1] == 90
    assert _FakeService.permissions_calls == [("drv-file-99", {"type": "anyone", "role": "reader"})]


def test_upload_cancellation_aborts_and_never_shares(tmp_path: Path) -> None:
    _FakeService.permissions_calls.clear()
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\nhello")

    client = GoogleDriveClient(data_dir=tmp_path, service_factory=lambda _c: _FakeService())
    client.attach_credentials_for_test(object(), "user@test.com")

    cancel = threading.Event()

    def on_progress(pct: int, _t: str) -> None:
        if pct >= 20:
            cancel.set()

    with pytest.raises(DriveCancelledError):
        client.upload_pdf(pdf, progress_cb=on_progress, cancel_event=cancel)
    assert _FakeService.permissions_calls == []


def test_error_translation_produces_actionable_ukrainian() -> None:
    assert "застаріла" in translate_drive_error(RuntimeError("invalid_grant: Token has been expired or revoked"))
    assert "місце" in translate_drive_error(RuntimeError("storageQuotaExceeded"))
    assert "з'єднання" in translate_drive_error(TimeoutError("The read operation timed out"))
    assert "Custom" in translate_drive_error(DriveError("Custom"))
