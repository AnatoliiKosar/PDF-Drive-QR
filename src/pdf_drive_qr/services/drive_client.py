"""Thread-safe Google Drive v3 client with bounded OAuth timeout, pagination, mkdir, upload & cancel."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Any

from pdf_drive_qr.core.workflow import validate_folder_name
from pdf_drive_qr.services.paths import (
    find_credentials_file,
    token_file_path,
    write_secret_file_atomic,
)

SCOPES = ["https://www.googleapis.com/auth/drive"]
UPLOAD_CHUNK_BYTES = 512 * 1024  # 512 KB for smooth chunk progress
MAX_FOLDERS_PER_QUERY = 500
OAUTH_TIMEOUT_SECONDS = 120


class DriveCancelledError(RuntimeError):
    """Raised when the user cancels an active Drive upload."""


class DriveError(RuntimeError):
    """Actionable Ukrainian error raised on Drive or OAuth failures."""


@dataclass(frozen=True)
class DriveFolder:
    id: str
    name: str
    parent_id: str


@dataclass(frozen=True)
class DriveUploadResult:
    file_id: str
    name: str
    share_url: str
    folder_id: str


def _escape_drive_query(text: str) -> str:
    return text.replace("\\", "\\\\").replace("'", "\\'")


def translate_drive_error(exc: Exception) -> str:
    """Convert raw Google API / network exceptions into actionable Ukrainian guidance."""
    if isinstance(exc, DriveError):
        return str(exc)
    if isinstance(exc, DriveCancelledError):
        return "Завантаження скасовано користувачем."
    msg = str(exc).lower()
    if "invalid_grant" in msg or "token has been expired or revoked" in msg:
        return "Сесія Google Drive застаріла або була відкликана. Натисніть «Підключити», щоб увійти повторно."
    if "access_denied" in msg:
        return "Доступ до Google Drive відхилено у браузері. Натисніть «Підключити», щоб спробувати ще раз."
    if "quota" in msg or "storagequotaexceeded" in msg:
        return "На Google Drive закінчилося вільне місце. Звільніть місце на диску та повторіть спробу."
    if "403" in msg or "insufficientpermissions" in msg or "forbidden" in msg:
        return "Немає прав на запис або спільний доступ у цій папці Google Drive. Оберіть іншу папку або перепідключіть акаунт."
    if "404" in msg or "notfound" in msg:
        return "Обрану папку на Google Drive не знайдено. Можливо, її видалили — оновіть список папок."
    if any(k in msg for k in ("timeout", "timed out", "connection", "nodename", "temporary failure", "network", "ssl")):
        return "Немає з'єднання з Google Drive або вичерпано час очікування. Перевірте інтернет і повторіть спробу — обраний PDF залишився на місці."
    return f"Помилка Google Drive: {exc}"


class GoogleDriveClient:
    """Thread-safe Google Drive v3 client.

    Builds an isolated ``googleapiclient`` service instance per operation so
    ``httplib2`` is never shared across concurrent threads.
    """

    def __init__(
        self,
        data_dir: Path | None = None,
        service_factory: Callable[[Any], Any] | None = None,
        oauth_timeout: int = OAUTH_TIMEOUT_SECONDS,
    ) -> None:
        self._data_dir = data_dir
        self._service_factory = service_factory
        self._oauth_timeout = oauth_timeout
        self._creds_lock = threading.RLock()
        self._creds: Any = None
        self._email: str = ""

    @property
    def email(self) -> str:
        with self._creds_lock:
            return self._email

    @property
    def is_connected(self) -> bool:
        with self._creds_lock:
            return self._creds is not None

    def has_saved_token(self) -> bool:
        return token_file_path(self._data_dir).is_file()

    def credentials_available(self) -> bool:
        return find_credentials_file(self._data_dir) is not None

    def _build_service(self, creds: Any) -> Any:
        if self._service_factory is not None:
            return self._service_factory(creds)
        from googleapiclient.discovery import build

        return build("drive", "v3", credentials=creds, cache_discovery=False)

    def _ensure_valid_creds(self) -> Any:
        with self._creds_lock:
            if self._creds is None:
                raise DriveError("Спочатку підключіться до Google Drive.")
            creds = self._creds
            if getattr(creds, "expired", False) and getattr(creds, "refresh_token", None):
                from google.auth.transport.requests import Request

                creds.refresh(Request())
                if hasattr(creds, "to_json"):
                    write_secret_file_atomic(token_file_path(self._data_dir), creds.to_json())
            return creds

    def connect(self, interactive: bool = True) -> str:
        """Authenticate using saved token or bounded-timeout OAuth browser flow."""
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow

            t_path = token_file_path(self._data_dir)
            creds = None
            with self._creds_lock:
                if t_path.is_file():
                    try:
                        creds = Credentials.from_authorized_user_file(str(t_path), SCOPES)
                    except Exception:
                        creds = None

            if not creds or not creds.valid:
                if creds and creds.expired and creds.refresh_token:
                    try:
                        creds.refresh(Request())
                    except Exception:
                        creds = None
                if not creds or not creds.valid:
                    if not interactive:
                        raise DriveError(
                            "Збережена сесія Google Drive потребує повторного входу. Натисніть «Підключити»."
                        )
                    creds_file = find_credentials_file(self._data_dir)
                    if creds_file is None:
                        raise DriveError(
                            "Файл credentials.json не знайдено. Покладіть OAuth credentials.json поруч із програмою або в папку даних додатка."
                        )
                    flow = InstalledAppFlow.from_client_secrets_file(str(creds_file), SCOPES)
                    try:
                        creds = flow.run_local_server(
                            port=0,
                            timeout_seconds=self._oauth_timeout,
                        )
                    except TypeError:
                        # Fallback if older google-auth-oauthlib lacks timeout_seconds
                        creds = flow.run_local_server(port=0)
                    except Exception as oauth_exc:
                        if "timeout" in str(oauth_exc).lower() or isinstance(oauth_exc, TimeoutError):
                            raise DriveError(
                                f"Час очікування входу в Google вичерпано ({self._oauth_timeout} с). Натисніть «Повторити» і завершіть авторизацію у браузері."
                            ) from oauth_exc
                        raise
                with self._creds_lock:
                    write_secret_file_atomic(t_path, creds.to_json())

            svc = self._build_service(creds)
            about = svc.about().get(fields="user(emailAddress)").execute()
            email = about["user"]["emailAddress"]
            with self._creds_lock:
                self._creds = creds
                self._email = email
            return email
        except DriveError:
            raise
        except Exception as exc:
            raise DriveError(translate_drive_error(exc)) from exc

    def attach_credentials_for_test(self, creds: Any, email: str) -> None:
        """Inject credentials in unit tests without running OAuth browser flow."""
        with self._creds_lock:
            self._creds = creds
            self._email = email

    def disconnect(self) -> None:
        """Clear local session and remove stored token.json from app data dir."""
        with self._creds_lock:
            self._creds = None
            self._email = ""
            t_path = token_file_path(self._data_dir)
            try:
                t_path.unlink(missing_ok=True)
            except OSError:
                pass

    def list_folders(
        self,
        parent_id: str = "root",
        search_query: str = "",
    ) -> list[DriveFolder]:
        """List non-trashed Drive folders with full nextPageToken pagination."""
        try:
            creds = self._ensure_valid_creds()
            svc = self._build_service(creds)
            safe_parent = _escape_drive_query(parent_id or "root")
            search = search_query.strip()
            if search:
                safe_search = _escape_drive_query(search)
                query = (
                    "mimeType='application/vnd.google-apps.folder' and trashed=false "
                    f"and name contains '{safe_search}'"
                )
            else:
                query = (
                    "mimeType='application/vnd.google-apps.folder' and trashed=false "
                    f"and '{safe_parent}' in parents"
                )

            folders: list[DriveFolder] = []
            page_token: str | None = None
            while len(folders) < MAX_FOLDERS_PER_QUERY:
                resp = (
                    svc.files()
                    .list(
                        q=query,
                        fields="nextPageToken, files(id, name, parents)",
                        orderBy="name_natural",
                        pageSize=100,
                        pageToken=page_token,
                        spaces="drive",
                    )
                    .execute()
                )
                for item in resp.get("files", []):
                    parents = item.get("parents") or [parent_id]
                    folders.append(
                        DriveFolder(
                            id=item["id"],
                            name=item["name"],
                            parent_id=parents[0],
                        )
                    )
                    if len(folders) >= MAX_FOLDERS_PER_QUERY:
                        break
                page_token = resp.get("nextPageToken")
                if not page_token:
                    break
            return folders
        except Exception as exc:
            raise DriveError(translate_drive_error(exc)) from exc

    def create_folder(self, parent_id: str, raw_name: str) -> DriveFolder:
        """Create a new folder inside ``parent_id``."""
        name = validate_folder_name(raw_name)
        try:
            creds = self._ensure_valid_creds()
            svc = self._build_service(creds)
            body: dict[str, Any] = {
                "name": name,
                "mimeType": "application/vnd.google-apps.folder",
            }
            if parent_id and parent_id != "root":
                body["parents"] = [parent_id]
            created = svc.files().create(body=body, fields="id, name").execute()
            return DriveFolder(
                id=created["id"],
                name=created["name"],
                parent_id=parent_id or "root",
            )
        except Exception as exc:
            raise DriveError(translate_drive_error(exc)) from exc

    def delete_file_best_effort(self, file_id: str) -> None:
        """Attempt best-effort cleanup of a cancelled remote upload."""
        if not file_id:
            return
        try:
            creds = self._ensure_valid_creds()
            svc = self._build_service(creds)
            svc.files().delete(fileId=file_id).execute()
        except Exception:
            pass

    def upload_pdf(
        self,
        pdf_path: Path,
        folder_id: str = "root",
        progress_cb: Callable[[int, str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> DriveUploadResult:
        """Upload a PDF with chunked progress and grant public anyone-reader access."""
        def report(pct: int, stage: str) -> None:
            if progress_cb:
                progress_cb(pct, stage)

        def check_cancel() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise DriveCancelledError("Завантаження скасовано.")

        file_id: str | None = None
        svc: Any = None
        try:
            from googleapiclient.http import MediaFileUpload

            check_cancel()
            creds = self._ensure_valid_creds()
            svc = self._build_service(creds)

            report(5, "Підготовка завантаження PDF…")
            meta: dict[str, Any] = {"name": pdf_path.name}
            if folder_id and folder_id != "root":
                meta["parents"] = [folder_id]

            media = MediaFileUpload(
                str(pdf_path),
                mimetype="application/pdf",
                chunksize=UPLOAD_CHUNK_BYTES,
                resumable=True,
            )
            request = svc.files().create(body=meta, media_body=media, fields="id, name")

            response = None
            last_pct = 5
            while response is None:
                check_cancel()
                status, response = request.next_chunk()
                if status is not None:
                    frac = max(0.0, min(1.0, float(status.progress())))
                    pct = max(last_pct, min(85, 5 + int(frac * 80)))
                    last_pct = pct
                    report(pct, f"Завантаження на Google Drive ({pct}%)…")

            file_id = response["id"]
            check_cancel()
            report(90, "Відкриття доступу за посиланням…")
            svc.permissions().create(
                fileId=file_id,
                body={"type": "anyone", "role": "reader"},
            ).execute()

            check_cancel()
            share_url = f"https://drive.google.com/file/d/{file_id}/view?usp=sharing"
            return DriveUploadResult(
                file_id=file_id,
                name=response.get("name", pdf_path.name),
                share_url=share_url,
                folder_id=folder_id or "root",
            )
        except DriveCancelledError:
            if file_id and svc is not None:
                try:
                    svc.files().delete(fileId=file_id).execute()
                except Exception:
                    pass
            raise
        except Exception as exc:
            raise DriveError(translate_drive_error(exc)) from exc
