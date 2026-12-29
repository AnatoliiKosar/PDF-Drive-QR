"""Application controller & JS<->Python bridge for pywebview and --web modes."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
import json
import os
from pathlib import Path
import platform
import threading
import time
from typing import Any, Callable
import uuid

from pdf_drive_qr.core.qr_engine import QRRenderOptions, render_qr_bundle
from pdf_drive_qr.core.workflow import (
    ValidationError,
    WorkflowError,
    WorkflowState,
    advance_progress,
    cancel_upload,
    clear_history_state,
    clear_pdf,
    complete_upload,
    connect_fail,
    connect_ok,
    connect_start,
    delete_history_item,
    disconnect,
    estimate_pdf_pages,
    fail_upload,
    format_file_size,
    hydrate_state,
    make_unique_output_name,
    normalize_link,
    record_link_qr,
    reset_error,
    select_folder,
    select_pdf,
    start_upload,
    validate_folder_name,
    validate_pdf_meta,
)
from pdf_drive_qr.services.drive_client import (
    DriveCancelledError,
    DriveError,
    DriveFolder,
    DriveUploadResult,
    GoogleDriveClient,
)
from pdf_drive_qr.services.paths import migrate_legacy_token_if_needed
from pdf_drive_qr.services.platform_ops import (
    copy_png_to_clipboard,
    copy_text_to_clipboard,
    open_external_url,
    open_path,
    reveal_in_file_manager,
)
from pdf_drive_qr.services.storage import LocalStorage

_ALLOWED_EXPORT_SUFFIXES = {".png", ".svg"}


class DemoDriveClient:
    """Offline fixture Drive client used exclusively in --demo preview mode."""

    def __init__(self) -> None:
        self._connected = True
        self._email = "studio.demo@gmail.com"
        self._folders: list[DriveFolder] = [
            DriveFolder(id="fld-clients", name="Клієнти 2026", parent_id="root"),
            DriveFolder(id="fld-menus", name="Меню та каталоги", parent_id="root"),
            DriveFolder(id="fld-events", name="Івенти і квитки", parent_id="root"),
            DriveFolder(id="fld-contracts", name="Договори", parent_id="fld-clients"),
            DriveFolder(id="fld-presentations", name="Презентації", parent_id="fld-clients"),
            DriveFolder(id="fld-spring", name="Весняний каталог", parent_id="fld-menus"),
        ]

    @property
    def email(self) -> str:
        return self._email if self._connected else ""

    @property
    def is_connected(self) -> bool:
        return self._connected

    def has_saved_token(self) -> bool:
        return self._connected

    def credentials_available(self) -> bool:
        return True

    def connect(self, interactive: bool = True) -> str:
        self._connected = True
        return self._email

    def disconnect(self) -> None:
        self._connected = False

    def list_folders(self, parent_id: str = "root", search_query: str = "") -> list[DriveFolder]:
        if not self._connected:
            raise DriveError("Спочатку підключіться до Google Drive.")
        q = search_query.strip().lower()
        if q:
            return [f for f in self._folders if q in f.name.lower()]
        return [f for f in self._folders if f.parent_id == (parent_id or "root")]

    def create_folder(self, parent_id: str, raw_name: str) -> DriveFolder:
        if not self._connected:
            raise DriveError("Спочатку підключіться до Google Drive.")
        name = validate_folder_name(raw_name)
        folder = DriveFolder(
            id=f"fld-{uuid.uuid4().hex[:8]}",
            name=name,
            parent_id=parent_id or "root",
        )
        self._folders.append(folder)
        return folder

    def delete_file_best_effort(self, file_id: str) -> None:
        return

    def upload_pdf(
        self,
        pdf_path: Path,
        folder_id: str = "root",
        progress_cb: Callable[[int, str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> DriveUploadResult:
        if not self._connected:
            raise DriveError("Спочатку підключіться до Google Drive.")
        steps = [
            (15, "Підготовка завантаження PDF…"),
            (45, "Завантаження на Google Drive (45%)…"),
            (80, "Завантаження на Google Drive (80%)…"),
            (92, "Відкриття доступу за посиланням…"),
        ]
        for pct, label in steps:
            if cancel_event is not None and cancel_event.is_set():
                raise DriveCancelledError("Завантаження скасовано користувачем.")
            if progress_cb:
                progress_cb(pct, label)
            time.sleep(0.08)
        fid = f"demo_{uuid.uuid4().hex[:14]}"
        return DriveUploadResult(
            file_id=fid,
            name=pdf_path.name,
            share_url=f"https://drive.google.com/file/d/{fid}/view?usp=sharing",
            folder_id=folder_id or "root",
        )


def _list_existing_names(directory: Path) -> list[str]:
    if not directory.is_dir():
        return []
    return [entry.name for entry in directory.iterdir()]


def _write_exclusive_unique_file(
    out_dir: Path,
    prefix: str,
    raw_stem: str,
    ext: str,
    payload: bytes,
    export_lock: threading.Lock,
) -> Path:
    """Atomically reserve & write a collision-free QR file using O_CREAT | O_EXCL.

    Never overwrites an existing file even under concurrent double-clicks or
    macOS APFS NFC/NFD case-insensitive collisions.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    with export_lock:
        extra_taken: list[str] = []
        for _ in range(1000):
            existing = _list_existing_names(out_dir) + extra_taken
            filename = make_unique_output_name(prefix, raw_stem, ext, existing)
            target = out_dir / filename
            try:
                fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            except FileExistsError:
                extra_taken.append(filename)
                continue
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                return target
            except Exception:
                target.unlink(missing_ok=True)
                raise
    raise OSError("Не вдалося підібрати вільне ім'я файлу в папці збереження.")


class AppBridge:
    """Thread-safe application controller exposed to the WebView frontend."""

    def __init__(
        self,
        storage: LocalStorage | None = None,
        drive: Any | None = None,
        demo_mode: bool = False,
        push_event_cb: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._demo_mode = demo_mode
        self._storage = storage or LocalStorage()
        self._drive = drive or (
            DemoDriveClient() if demo_mode else GoogleDriveClient(self._storage.data_dir)
        )
        self._push_event_cb = push_event_cb
        self._window: Any = None

        self._lock = threading.RLock()
        self._emit_lock = threading.Lock()
        self._export_lock = threading.Lock()
        self._state_seq: int = 0
        self._cancel_event: threading.Event | None = None
        self._stage_text: str = ""
        self._pdf_meta: dict[str, Any] | None = None
        self._current_preview: dict[str, Any] | None = None
        self._current_png_bytes: bytes = b""
        self._current_svg_text: str = ""

        # Initialize persisted settings & migrate legacy token once (real mode only)
        settings = self._storage.load_settings()
        if not demo_mode and not settings.legacy_token_migrated:
            migrated = migrate_legacy_token_if_needed(
                data_dir=self._storage.data_dir,
                already_migrated=settings.legacy_token_migrated,
            )
            if migrated:
                settings = self._storage.update_settings(legacy_token_migrated=True)

        history = self._storage.load_history()
        self._state: WorkflowState = hydrate_state(
            folder_id=settings.last_folder_id,
            folder_name=settings.last_folder_name,
            history_count=len(history),
        )

        if demo_mode:
            self._seed_demo_state()

    def _seed_demo_state(self) -> None:
        """Populate realistic demo workspace so visual checks test live QR + history."""
        self._state = connect_ok(connect_start(self._state), "studio.demo@gmail.com")
        demo_url = "https://drive.google.com/file/d/1DemoStudioCatalog2026/view?usp=sharing"
        settings = self._storage.load_settings()
        qr = render_qr_bundle(
            demo_url,
            QRRenderOptions(
                caption="Каталог_Весна_2026.pdf",
                show_caption=settings.show_caption,
                error_correction=settings.error_correction,  # type: ignore[arg-type]
            ),
        )
        self._current_png_bytes = qr.png_bytes
        self._current_svg_text = qr.svg_text
        self._current_preview = {
            "id": "demo-item-1",
            "kind": "pdf",
            "title": "Каталог_Весна_2026.pdf",
            "url": demo_url,
            "data_uri": qr.data_uri,
            "width": qr.width,
            "height": qr.height,
            "qr_png_path": str(Path(settings.output_dir) / "QR_Каталог_Весна_2026.png"),
            "qr_svg_path": "",
            "folder_name": "Меню та каталоги",
            "file_size": "2.4 МБ",
            "created_at": "2026-12-29 21:40",
        }
        if not self._storage.load_history():
            self._storage.add_history(
                {
                    "id": "demo-item-2",
                    "kind": "link",
                    "title": "deadinternet.com/menu",
                    "url": "https://deadinternet.com/menu",
                    "qr_png_path": str(Path(settings.output_dir) / "QR_link_20261229.png"),
                    "qr_svg_path": "",
                    "folder_name": "Посилання",
                    "file_size": "",
                    "created_at": "2026-12-29 20:15",
                }
            )
            self._storage.add_history(
                {
                    "id": "demo-item-1",
                    "kind": "pdf",
                    "title": "Каталог_Весна_2026.pdf",
                    "url": demo_url,
                    "qr_png_path": str(Path(settings.output_dir) / "QR_Каталог_Весна_2026.png"),
                    "qr_svg_path": "",
                    "folder_name": "Меню та каталоги",
                    "file_size": "2.4 МБ",
                    "created_at": "2026-12-29 21:40",
                }
            )
            self._state = record_link_qr(record_link_qr(self._state))

    def _attach_window(self, window: Any) -> None:
        """Bind native pywebview window (private so pywebview never exposes it to JS)."""
        self._window = window

    def _bump_seq_locked(self) -> int:
        self._state_seq += 1
        return self._state_seq

    def _snapshot(self) -> dict[str, Any]:
        with self._lock:
            settings = self._storage.load_settings()
            history = self._storage.load_history()
            return {
                "state_seq": self._state_seq,
                "state": asdict(self._state),
                "settings": asdict(settings),
                "history": history,
                "pdf_meta": self._pdf_meta,
                "current_preview": self._current_preview,
                "stage_text": self._stage_text,
                "credentials_available": self._drive.credentials_available(),
                "has_saved_token": self._drive.has_saved_token(),
                "platform": platform.system(),
                "demo_mode": self._demo_mode,
                "data_dir": str(self._storage.data_dir),
            }

    def _emit_state(self) -> None:
        """Push the latest state snapshot to UI strictly outside ``self._lock``."""
        with self._emit_lock:
            payload = self._snapshot()
            if self._push_event_cb is not None:
                try:
                    self._push_event_cb(payload)
                except Exception:
                    pass
            if self._window is not None:
                encoded = json.dumps(payload, ensure_ascii=False)
                try:
                    self._window.evaluate_js(
                        f"window.__onAppState && window.__onAppState({encoded});"
                    )
                except Exception:
                    pass

    def _is_allowed_qr_path(self, target: Path) -> bool:
        """Only allow opening/revealing known QR PNG/SVG files or files inside output_dir."""
        resolved = target.resolve()
        if resolved.suffix.lower() not in _ALLOWED_EXPORT_SUFFIXES:
            return False
        settings = self._storage.load_settings()
        try:
            out_dir = Path(settings.output_dir).expanduser().resolve()
            if resolved.is_relative_to(out_dir):
                return True
        except OSError:
            pass
        known_paths: set[str] = set()
        if self._current_preview:
            for key in ("qr_png_path", "qr_svg_path"):
                val = self._current_preview.get(key)
                if isinstance(val, str) and val.strip():
                    known_paths.add(str(Path(val).expanduser().resolve()))
        for item in self._storage.load_history():
            for key in ("qr_png_path", "qr_svg_path"):
                val = item.get(key)
                if isinstance(val, str) and val.strip():
                    known_paths.add(str(Path(val).expanduser().resolve()))
        return str(resolved) in known_paths

    # ── Public API methods (callable from JS via pywebview or /api/<name>) ──

    def get_bootstrap(self) -> dict[str, Any]:
        return self._snapshot()

    def dismiss_error(self) -> dict[str, Any]:
        with self._lock:
            if self._state.auth == "error" or self._state.job_status == "error":
                self._state = reset_error(self._state)
                self._bump_seq_locked()
            snap = self._snapshot()
        self._emit_state()
        return {"ok": True, "snapshot": snap}

    def connect_drive(self, interactive: bool = True) -> dict[str, Any]:
        with self._lock:
            if self._state.auth in ("connected", "connecting"):
                return {"ok": True, "snapshot": self._snapshot()}
            try:
                self._state = connect_start(self._state)
            except WorkflowError as exc:
                return {"ok": False, "error": str(exc)}
            self._stage_text = "Підключення до Google Drive…"
            self._bump_seq_locked()
            snap = self._snapshot()
        # Emit strictly outside self._lock to avoid Cocoa semaphore deadlocks
        self._emit_state()

        def worker() -> None:
            try:
                email = self._drive.connect(interactive=interactive)
                with self._lock:
                    if self._state.auth == "connecting":
                        self._state = connect_ok(self._state, email)
                    self._stage_text = ""
                    self._bump_seq_locked()
                self._emit_state()
            except Exception as exc:
                msg = str(exc)
                with self._lock:
                    if self._state.auth == "connecting":
                        self._state = connect_fail(self._state, msg)
                    self._stage_text = ""
                    self._bump_seq_locked()
                self._emit_state()

        threading.Thread(target=worker, daemon=True, name="drive-auth").start()
        return {"ok": True, "snapshot": snap}

    def disconnect_drive(self) -> dict[str, Any]:
        with self._lock:
            try:
                self._state = disconnect(self._state)
            except WorkflowError as exc:
                return {"ok": False, "error": str(exc)}
            self._drive.disconnect()
            self._storage.update_settings(
                last_folder_id="root",
                last_folder_name="Мій диск",
                legacy_token_migrated=True,
            )
            self._stage_text = ""
            self._bump_seq_locked()
            snap = self._snapshot()
        self._emit_state()
        return {"ok": True, "snapshot": snap}

    def list_folders(self, parent_id: str = "root", search_query: str = "") -> dict[str, Any]:
        try:
            folders = self._drive.list_folders(
                parent_id=parent_id or "root",
                search_query=search_query or "",
            )
            return {
                "ok": True,
                "parent_id": parent_id or "root",
                "search_query": search_query or "",
                "folders": [asdict(f) for f in folders],
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc), "folders": []}

    def create_folder(self, parent_id: str, name: str) -> dict[str, Any]:
        try:
            folder = self._drive.create_folder(parent_id=parent_id or "root", raw_name=name)
            return {"ok": True, "folder": asdict(folder)}
        except (ValidationError, DriveError, Exception) as exc:
            return {"ok": False, "error": str(exc)}

    def select_folder(self, folder_id: str, folder_name: str) -> dict[str, Any]:
        with self._lock:
            try:
                self._state = select_folder(self._state, folder_id, folder_name)
            except WorkflowError as exc:
                return {"ok": False, "error": str(exc)}
            self._storage.update_settings(
                last_folder_id=self._state.selected_folder_id,
                last_folder_name=self._state.selected_folder_name,
            )
            self._bump_seq_locked()
            snap = self._snapshot()
        self._emit_state()
        return {"ok": True, "snapshot": snap}

    def pick_pdf(self) -> dict[str, Any]:
        with self._lock:
            if self._state.job_status == "uploading":
                return {
                    "ok": False,
                    "error": "Зачекайте завершення поточного завантаження, щоб змінити PDF.",
                }
        if self._window is None:
            return {
                "ok": False,
                "error": "Нативний діалог доступний у вікні додатка. Запустіть без --web для вибору файлу.",
            }
        import webview

        result = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=("PDF файли (*.pdf)",),
        )
        if not result:
            return {"ok": True, "cancelled": True, "snapshot": self._snapshot()}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        return self.select_pdf_path(chosen)

    def select_pdf_path(self, raw_path: str) -> dict[str, Any]:
        if not isinstance(raw_path, str) or not raw_path.strip():
            return {"ok": False, "error": "Шлях до PDF-файлу порожній."}
        path = Path(raw_path.strip()).expanduser()
        if not path.is_file():
            return {"ok": False, "error": f"Файл не знайдено: {path.name or raw_path}"}
        try:
            size_bytes = path.stat().st_size
            with open(path, "rb") as handle:
                header = handle.read(1024)
            valid, err_msg = validate_pdf_meta(path.name, size_bytes, header)
            if not valid:
                return {"ok": False, "error": err_msg}

            pages: int | None = None
            if size_bytes <= 25 * 1024 * 1024:
                pages = estimate_pdf_pages(path.read_bytes())
        except OSError as exc:
            return {"ok": False, "error": f"Не вдалося прочитати PDF-файл: {exc}"}

        with self._lock:
            try:
                self._state = select_pdf(self._state, str(path))
            except WorkflowError as exc:
                return {"ok": False, "error": str(exc)}
            self._pdf_meta = {
                "path": str(path),
                "name": path.name,
                "size_bytes": size_bytes,
                "size_label": format_file_size(size_bytes),
                "pages": pages,
            }
            self._bump_seq_locked()
            snap = self._snapshot()
        self._emit_state()
        return {"ok": True, "snapshot": snap}

    def clear_pdf(self) -> dict[str, Any]:
        with self._lock:
            try:
                self._state = clear_pdf(self._state)
            except WorkflowError as exc:
                return {"ok": False, "error": str(exc)}
            self._pdf_meta = None
            self._bump_seq_locked()
            snap = self._snapshot()
        self._emit_state()
        return {"ok": True, "snapshot": snap}

    def pick_output_dir(self) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False, "error": "Нативний вибір папки доступний у вікні додатка."}
        import webview

        settings = self._storage.load_settings()
        result = self._window.create_file_dialog(
            webview.FileDialog.FOLDER,
            directory=settings.output_dir,
        )
        if not result:
            return {"ok": True, "cancelled": True, "snapshot": self._snapshot()}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        return self.update_settings({"output_dir": chosen})

    def update_settings(self, patch: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        if isinstance(patch, dict):
            merged.update(patch)
        elif patch is not None:
            return {"ok": False, "error": "Невірний формат налаштувань."}
        merged.update(kwargs)
        if not merged:
            return {"ok": False, "error": "Немає параметрів для оновлення."}
        with self._lock:
            if "output_dir" in merged:
                raw_dir = str(merged["output_dir"]).strip()
                if not raw_dir:
                    return {"ok": False, "error": "Папка збереження не може бути порожньою."}
                merged["output_dir"] = str(Path(raw_dir).expanduser())
            settings = self._storage.update_settings(**merged)
            if self._current_preview and any(
                k in merged for k in ("show_caption", "error_correction")
            ):
                self._rerender_preview_locked(settings)
            self._bump_seq_locked()
            snap = self._snapshot()
        self._emit_state()
        return {"ok": True, "snapshot": snap}

    def _rerender_preview_locked(self, settings: Any) -> None:
        if not self._current_preview:
            return
        url = self._current_preview["url"]
        title = self._current_preview["title"]
        qr = render_qr_bundle(
            url,
            QRRenderOptions(
                caption=title,
                show_caption=settings.show_caption,
                error_correction=settings.error_correction,
            ),
        )
        self._current_png_bytes = qr.png_bytes
        self._current_svg_text = qr.svg_text
        self._current_preview = {
            **self._current_preview,
            "data_uri": qr.data_uri,
            "width": qr.width,
            "height": qr.height,
        }

    def start_pdf_upload(self) -> dict[str, Any]:
        with self._lock:
            if self._state.auth != "connected":
                return {"ok": False, "error": "Спочатку підключіться до Google Drive у верхній панелі."}
            if not self._state.selected_pdf:
                return {"ok": False, "error": "Оберіть PDF-файл або перетягніть його у зону завантаження."}
            pdf_path = Path(self._state.selected_pdf)
            if not pdf_path.is_file():
                return {"ok": False, "error": f"Обраний файл зник з диска: {pdf_path.name}. Оберіть його знову."}
            try:
                self._state = start_upload(self._state)
            except WorkflowError as exc:
                return {"ok": False, "error": str(exc)}

            job_id = self._state.active_job_id
            folder_id = self._state.selected_folder_id
            folder_name = self._state.selected_folder_name
            pdf_size_label = (self._pdf_meta or {}).get("size_label", "")
            settings = self._storage.load_settings()
            cancel_ev = threading.Event()
            self._cancel_event = cancel_ev
            self._stage_text = "Підготовка завантаження…"
            self._bump_seq_locked()
            snap = self._snapshot()
        self._emit_state()

        def worker() -> None:
            uploaded_file_id: str | None = None

            def on_progress(pct: int, text: str) -> None:
                with self._lock:
                    if self._state.active_job_id != job_id or self._state.job_status != "uploading":
                        return
                    clamped = max(self._state.upload_progress, min(95, int(pct)))
                    self._state = advance_progress(self._state, clamped)
                    self._stage_text = text
                    self._bump_seq_locked()
                self._emit_state()

            try:
                upload_res = self._drive.upload_pdf(
                    pdf_path=pdf_path,
                    folder_id=folder_id,
                    progress_cb=on_progress,
                    cancel_event=cancel_ev,
                )
                uploaded_file_id = upload_res.file_id
                if cancel_ev.is_set():
                    raise DriveCancelledError("Завантаження скасовано користувачем.")

                on_progress(95, "Генерація QR-коду…")

                qr = render_qr_bundle(
                    upload_res.share_url,
                    QRRenderOptions(
                        caption=pdf_path.name,
                        show_caption=settings.show_caption,
                        error_correction=settings.error_correction,  # type: ignore[arg-type]
                    ),
                )
                if cancel_ev.is_set():
                    raise DriveCancelledError("Завантаження скасовано користувачем.")

                out_dir = Path(settings.output_dir)
                png_path = _write_exclusive_unique_file(
                    out_dir, "QR", pdf_path.stem, "png", qr.png_bytes, self._export_lock
                )

                svg_path_str = ""
                if settings.save_svg_alongside:
                    svg_path = _write_exclusive_unique_file(
                        out_dir, "QR", pdf_path.stem, "svg", qr.svg_text.encode("utf-8"), self._export_lock
                    )
                    svg_path_str = str(svg_path)

                record_id = f"pdf-{uuid.uuid4().hex[:10]}"
                now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
                record = {
                    "id": record_id,
                    "kind": "pdf",
                    "title": pdf_path.name,
                    "url": upload_res.share_url,
                    "qr_png_path": str(png_path),
                    "qr_svg_path": svg_path_str,
                    "folder_name": folder_name,
                    "file_size": pdf_size_label,
                    "drive_file_id": upload_res.file_id,
                    "created_at": now_str,
                }

                with self._lock:
                    if cancel_ev.is_set():
                        raise DriveCancelledError("Завантаження скасовано користувачем.")
                    if self._state.active_job_id != job_id or self._state.job_status != "uploading":
                        return
                    # Persist history BEFORE transitioning state to done so storage errors trigger fail_upload cleanly
                    self._storage.add_history(record)
                    self._state = advance_progress(self._state, 100)
                    self._state = complete_upload(self._state)
                    self._current_png_bytes = qr.png_bytes
                    self._current_svg_text = qr.svg_text
                    self._current_preview = {
                        **record,
                        "data_uri": qr.data_uri,
                        "width": qr.width,
                        "height": qr.height,
                    }
                    self._stage_text = ""
                    self._cancel_event = None
                    self._bump_seq_locked()
                self._emit_state()

            except DriveCancelledError:
                if uploaded_file_id and hasattr(self._drive, "delete_file_best_effort"):
                    self._drive.delete_file_best_effort(uploaded_file_id)
                with self._lock:
                    if self._state.active_job_id == job_id and self._state.job_status == "uploading":
                        self._state = cancel_upload(self._state)
                    self._stage_text = ""
                    self._cancel_event = None
                    self._bump_seq_locked()
                self._emit_state()
            except Exception as exc:
                msg = str(exc)
                with self._lock:
                    if self._state.active_job_id == job_id and self._state.job_status == "uploading":
                        self._state = fail_upload(self._state, msg)
                    self._stage_text = ""
                    self._cancel_event = None
                    self._bump_seq_locked()
                self._emit_state()

        threading.Thread(target=worker, daemon=True, name=f"upload-{job_id}").start()
        return {"ok": True, "snapshot": snap}

    def cancel_active_upload(self) -> dict[str, Any]:
        with self._lock:
            if self._state.job_status != "uploading":
                return {"ok": False, "error": "Немає активного завантаження для скасування."}
            if self._cancel_event is not None:
                self._cancel_event.set()
            self._stage_text = "Скасування завантаження…"
            self._bump_seq_locked()
            snap = self._snapshot()
        self._emit_state()
        return {"ok": True, "snapshot": snap}

    def generate_link_qr(self, raw_link: str, custom_label: str = "") -> dict[str, Any]:
        try:
            url = normalize_link(raw_link)
        except ValidationError as exc:
            return {"ok": False, "error": str(exc)}

        with self._lock:
            if self._state.job_status == "uploading":
                return {"ok": False, "error": "Зачекайте завершення поточного завантаження PDF."}
            settings = self._storage.load_settings()

        label = custom_label.strip() if isinstance(custom_label, str) and custom_label.strip() else url
        try:
            qr = render_qr_bundle(
                url,
                QRRenderOptions(
                    caption=label,
                    show_caption=settings.show_caption,
                    error_correction=settings.error_correction,  # type: ignore[arg-type]
                ),
            )
            out_dir = Path(settings.output_dir)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            stem_hint = custom_label.strip() if isinstance(custom_label, str) and custom_label.strip() else f"link_{stamp}"
            png_path = _write_exclusive_unique_file(
                out_dir, "QR", stem_hint, "png", qr.png_bytes, self._export_lock
            )

            svg_path_str = ""
            if settings.save_svg_alongside:
                svg_path = _write_exclusive_unique_file(
                    out_dir, "QR", stem_hint, "svg", qr.svg_text.encode("utf-8"), self._export_lock
                )
                svg_path_str = str(svg_path)
        except Exception as exc:
            return {"ok": False, "error": f"Не вдалося зберегти QR-код: {exc}"}

        record = {
            "id": f"lnk-{uuid.uuid4().hex[:10]}",
            "kind": "link",
            "title": label,
            "url": url,
            "qr_png_path": str(png_path),
            "qr_svg_path": svg_path_str,
            "folder_name": "Посилання",
            "file_size": "",
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }

        with self._lock:
            try:
                next_state = record_link_qr(self._state)
                self._storage.add_history(record)
                self._state = next_state
            except (WorkflowError, OSError) as exc:
                return {"ok": False, "error": str(exc)}
            self._current_png_bytes = qr.png_bytes
            self._current_svg_text = qr.svg_text
            self._current_preview = {
                **record,
                "data_uri": qr.data_uri,
                "width": qr.width,
                "height": qr.height,
            }
            self._bump_seq_locked()
            snap = self._snapshot()
        self._emit_state()
        return {"ok": True, "snapshot": snap}

    def save_current_svg(self) -> dict[str, Any]:
        with self._lock:
            if not self._current_preview or not self._current_svg_text:
                return {"ok": False, "error": "Спочатку створіть або оберіть QR-код."}
            settings = self._storage.load_settings()
            title = self._current_preview["title"]
            svg_text = self._current_svg_text

        try:
            out_dir = Path(settings.output_dir)
            stem = Path(title).stem if title.lower().endswith(".pdf") else title
            svg_path = _write_exclusive_unique_file(
                out_dir, "QR", stem, "svg", svg_text.encode("utf-8"), self._export_lock
            )
        except Exception as exc:
            return {"ok": False, "error": f"Не вдалося зберегти SVG: {exc}"}

        with self._lock:
            if self._current_preview:
                self._current_preview = {**self._current_preview, "qr_svg_path": str(svg_path)}
            self._bump_seq_locked()
            snap = self._snapshot()
        self._emit_state()
        return {"ok": True, "path": str(svg_path), "snapshot": snap}

    def preview_history_item(self, record_id: str) -> dict[str, Any]:
        with self._lock:
            items = self._storage.load_history()
            match = next((it for it in items if it.get("id") == record_id), None)
            if not match:
                return {"ok": False, "error": "Запис не знайдено в історії."}
            settings = self._storage.load_settings()
            qr = render_qr_bundle(
                match["url"],
                QRRenderOptions(
                    caption=match["title"],
                    show_caption=settings.show_caption,
                    error_correction=settings.error_correction,  # type: ignore[arg-type]
                ),
            )
            self._current_png_bytes = qr.png_bytes
            self._current_svg_text = qr.svg_text
            self._current_preview = {
                **match,
                "data_uri": qr.data_uri,
                "width": qr.width,
                "height": qr.height,
            }
            self._bump_seq_locked()
            snap = self._snapshot()
        self._emit_state()
        return {"ok": True, "snapshot": snap}

    def delete_history_item(self, record_id: str) -> dict[str, Any]:
        with self._lock:
            before = self._storage.load_history()
            after = self._storage.delete_history(record_id)
            if len(after) < len(before) and self._state.history_count > 0:
                self._state = delete_history_item(self._state)
            if self._current_preview and self._current_preview.get("id") == record_id:
                self._current_preview = None
                self._current_png_bytes = b""
                self._current_svg_text = ""
            self._bump_seq_locked()
            snap = self._snapshot()
        self._emit_state()
        return {"ok": True, "snapshot": snap}

    def clear_history(self) -> dict[str, Any]:
        with self._lock:
            self._storage.clear_history()
            if self._state.history_count > 0:
                self._state = clear_history_state(self._state)
            self._bump_seq_locked()
            snap = self._snapshot()
        self._emit_state()
        return {"ok": True, "snapshot": snap}

    def copy_link(self, url: str = "") -> dict[str, Any]:
        target = (
            url.strip()
            if isinstance(url, str) and url.strip()
            else (self._current_preview or {}).get("url", "")
        )
        if not target:
            return {"ok": False, "error": "Немає посилання для копіювання."}
        ok = copy_text_to_clipboard(target)
        return {"ok": ok, "error": "" if ok else "Не вдалося скопіювати в буфер обміну."}

    def copy_qr_image(self) -> dict[str, Any]:
        with self._lock:
            png_bytes = self._current_png_bytes
        if not png_bytes:
            return {"ok": False, "error": "Немає QR-зображення для копіювання."}
        ok = copy_png_to_clipboard(png_bytes)
        return {
            "ok": ok,
            "error": "" if ok else "Копіювання зображення в буфер підтримується на macOS.",
        }

    def open_qr_file(self, path_str: str = "") -> dict[str, Any]:
        raw = path_str.strip() if isinstance(path_str, str) and path_str.strip() else (self._current_preview or {}).get("qr_png_path", "")
        if not raw:
            return {"ok": False, "error": "Файл QR ще не збережено на диск."}
        path = Path(raw).expanduser()
        if not self._is_allowed_qr_path(path):
            return {"ok": False, "error": "Можна відкривати лише збережені QR-файли (.png або .svg)."}
        if not path.is_file():
            return {"ok": False, "error": f"Файл не знайдено на диску: {path.name}"}
        return {"ok": open_path(path)}

    def reveal_qr_file(self, path_str: str = "") -> dict[str, Any]:
        raw = path_str.strip() if isinstance(path_str, str) and path_str.strip() else (self._current_preview or {}).get("qr_png_path", "")
        if not raw:
            return {"ok": False, "error": "Файл QR ще не збережено на диск."}
        path = Path(raw).expanduser()
        if not self._is_allowed_qr_path(path):
            return {"ok": False, "error": "Можна показувати у Finder лише збережені QR-файли (.png або .svg)."}
        if not path.is_file():
            return {"ok": False, "error": f"Файл не знайдено на диску: {path.name}"}
        return {"ok": reveal_in_file_manager(path)}

    def open_drive_url(self, url: str = "") -> dict[str, Any]:
        target = url.strip() if isinstance(url, str) and url.strip() else (self._current_preview or {}).get("url", "")
        if not target:
            return {"ok": False, "error": "Немає посилання для відкриття."}
        ok = open_external_url(target)
        return {"ok": ok, "error": "" if ok else "Можна відкривати лише http:// або https:// посилання."}
