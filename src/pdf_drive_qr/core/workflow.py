"""Pure workflow state machine and validation rules for PDF Drive QR.

Zero I/O, zero network, zero UI dependencies. Every transition validates its
preconditions strictly and raises WorkflowError on refusal so the formal
property verifier can exercise both allowed and refused paths exhaustively.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, replace
import re
from typing import Any, Literal
import unicodedata

AuthStatus = Literal["disconnected", "connecting", "connected", "error"]
JobStatus = Literal["idle", "uploading", "done", "error", "cancelled"]

MAX_HISTORY = 100
MAX_FILENAME_STEM = 80
MAX_FOLDER_NAME = 120
MAX_LINK_LENGTH = 2048
MAX_PDF_BYTES = 500 * 1024 * 1024  # 500 MB

_FORBIDDEN_FILE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WHITESPACE_RUN = re.compile(r"\s+")
_CTRL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_BLOCKED_SCHEMES = ("javascript:", "vbscript:", "data:", "file:")
_PDF_PAGE_PATTERN = re.compile(rb"/Type\s*/Page(?![a-zA-Z])")
_ROOT_FOLDER_ID = "root"
_ROOT_FOLDER_NAME = "Мій диск"


class WorkflowError(ValueError):
    """Raised when a workflow state transition violates its preconditions."""


class ValidationError(ValueError):
    """Raised when user-provided input fails domain validation."""


@dataclass(frozen=True)
class WorkflowState:
    """Immutable snapshot of the application workflow state."""

    auth: AuthStatus = "disconnected"
    account_email: str = ""
    job_status: JobStatus = "idle"
    upload_progress: int = 0
    selected_pdf: str = ""
    selected_folder_id: str = _ROOT_FOLDER_ID
    selected_folder_name: str = _ROOT_FOLDER_NAME
    active_job_id: int = 0
    error_code: str = ""
    history_count: int = 0


def initial_state() -> WorkflowState:
    """Return a clean initial workflow state."""
    return WorkflowState()


def hydrate_state(
    folder_id: str = _ROOT_FOLDER_ID,
    folder_name: str = _ROOT_FOLDER_NAME,
    history_count: int = 0,
    max_history: int = MAX_HISTORY,
) -> WorkflowState:
    """Safely construct an initial state from persisted disk values within invariants."""
    cap = _require_whole_int(max_history, "max_history")
    if cap < 1:
        raise WorkflowError("Ліміт історії має бути не менше 1.")
    count = _require_whole_int(history_count, "history_count")
    bounded_count = max(0, min(count, cap))
    clean_id = folder_id.strip() if isinstance(folder_id, str) and folder_id.strip() else _ROOT_FOLDER_ID
    clean_name = folder_name.strip() if isinstance(folder_name, str) and folder_name.strip() else _ROOT_FOLDER_NAME
    return WorkflowState(
        selected_folder_id=clean_id,
        selected_folder_name=clean_name,
        history_count=bounded_count,
    )


def _require_non_empty_text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise WorkflowError(f"Поле {field} має бути текстом.")
    cleaned = value.strip()
    if not cleaned:
        raise WorkflowError(f"Поле {field} не може бути порожнім.")
    return cleaned


def _require_whole_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise WorkflowError(f"Поле {field} має бути цілим числом.")
    return value


def connect_start(state: WorkflowState) -> WorkflowState:
    """Begin Google Drive authentication."""
    if state.job_status == "uploading":
        raise WorkflowError("Не можна перепідключати Google Drive під час активного завантаження.")
    if state.auth not in ("disconnected", "error"):
        raise WorkflowError("Підключення до Google Drive вже виконується або активне.")
    next_job = "idle" if state.job_status == "error" else state.job_status
    return replace(state, auth="connecting", job_status=next_job, error_code="")


def connect_ok(state: WorkflowState, email: str) -> WorkflowState:
    """Finish Google Drive authentication successfully."""
    if state.auth != "connecting":
        raise WorkflowError("Завершити підключення можна лише зі стану очікування входу.")
    cleaned = _require_non_empty_text(email, "email")
    if "@" not in cleaned or " " in cleaned:
        raise WorkflowError("Некоректна email-адреса Google-акаунту.")
    return replace(state, auth="connected", account_email=cleaned, error_code="")


def connect_fail(state: WorkflowState, error_code: str) -> WorkflowState:
    """Record a failed Google Drive authentication attempt."""
    if state.auth != "connecting":
        raise WorkflowError("Зафіксувати помилку входу можна лише зі стану підключення.")
    cleaned = _require_non_empty_text(error_code, "error_code")
    return replace(state, auth="error", account_email="", error_code=cleaned)


def disconnect(state: WorkflowState) -> WorkflowState:
    """Sign out of Google Drive and reset selected Drive folder to root."""
    if state.job_status == "uploading":
        raise WorkflowError("Не можна вийти з Google Drive під час активного завантаження.")
    if state.auth not in ("connected", "error"):
        raise WorkflowError("Немає активного підключення Google Drive для виходу.")
    next_job = "idle" if state.job_status == "error" else state.job_status
    return replace(
        state,
        auth="disconnected",
        account_email="",
        job_status=next_job,
        selected_folder_id=_ROOT_FOLDER_ID,
        selected_folder_name=_ROOT_FOLDER_NAME,
        error_code="",
    )


def reset_error(state: WorkflowState) -> WorkflowState:
    """Dismiss a displayed auth or upload error cleanly without losing selections."""
    if state.auth != "error" and state.job_status != "error":
        raise WorkflowError("Немає активної помилки для закриття.")
    next_auth: AuthStatus = "disconnected" if state.auth == "error" else state.auth
    next_job: JobStatus = "idle" if state.job_status == "error" else state.job_status
    return replace(state, auth=next_auth, job_status=next_job, error_code="")


def select_pdf(state: WorkflowState, pdf_path: str) -> WorkflowState:
    """Select a local PDF file path for upload."""
    if state.job_status == "uploading":
        raise WorkflowError("Зачекайте завершення завантаження, щоб змінити PDF.")
    cleaned = _require_non_empty_text(pdf_path, "pdf_path")
    if not cleaned.lower().endswith(".pdf"):
        raise WorkflowError("Обраний файл має мати розширення .pdf.")
    next_error = "" if state.auth != "error" else state.error_code
    return replace(
        state,
        selected_pdf=cleaned,
        job_status="idle",
        upload_progress=0,
        error_code=next_error,
    )


def clear_pdf(state: WorkflowState) -> WorkflowState:
    """Clear the currently selected PDF file."""
    if state.job_status == "uploading":
        raise WorkflowError("Не можна прибрати PDF під час активного завантаження.")
    if not state.selected_pdf:
        raise WorkflowError("Немає обраного PDF-файлу.")
    next_error = "" if state.auth != "error" else state.error_code
    return replace(
        state,
        selected_pdf="",
        job_status="idle",
        upload_progress=0,
        error_code=next_error,
    )


def select_folder(
    state: WorkflowState, folder_id: str, folder_name: str
) -> WorkflowState:
    """Choose a target Google Drive folder."""
    if state.auth != "connected":
        raise WorkflowError("Спочатку підключіться до Google Drive, щоб обрати папку.")
    if state.job_status == "uploading":
        raise WorkflowError("Не можна змінювати папку призначення під час активного завантаження.")
    cleaned_id = _require_non_empty_text(folder_id, "folder_id")
    cleaned_name = _require_non_empty_text(folder_name, "folder_name")
    return replace(
        state,
        selected_folder_id=cleaned_id,
        selected_folder_name=cleaned_name,
    )


def start_upload(state: WorkflowState) -> WorkflowState:
    """Start uploading the selected PDF. Refuses concurrent/double uploads."""
    if state.auth != "connected":
        raise WorkflowError("Спочатку підключіться до Google Drive у верхній панелі.")
    if state.job_status == "uploading":
        raise WorkflowError("Завантаження вже виконується. Зачекайте завершення або скасуйте його.")
    if not state.selected_pdf:
        raise WorkflowError("Оберіть PDF-файл перед початком завантаження.")
    return replace(
        state,
        job_status="uploading",
        upload_progress=0,
        active_job_id=state.active_job_id + 1,
        error_code="",
    )


def advance_progress(state: WorkflowState, pct: int) -> WorkflowState:
    """Advance upload progress monotonically within 0..100."""
    if state.job_status != "uploading":
        raise WorkflowError("Немає активного завантаження для оновлення прогресу.")
    value = _require_whole_int(pct, "pct")
    if value < 0 or value > 100:
        raise WorkflowError("Прогрес завантаження має бути від 0 до 100.")
    if value < state.upload_progress:
        raise WorkflowError("Прогрес завантаження не може зменшуватися.")
    return replace(state, upload_progress=value)


def complete_upload(
    state: WorkflowState, max_history: int = MAX_HISTORY
) -> WorkflowState:
    """Mark an active upload complete once progress reaches 100%."""
    cap = _require_whole_int(max_history, "max_history")
    if cap < 1:
        raise WorkflowError("Ліміт історії має бути не менше 1.")
    if state.job_status != "uploading":
        raise WorkflowError("Немає активного завантаження для завершення.")
    if state.upload_progress != 100:
        raise WorkflowError("Завантаження має досягти 100% перед завершенням.")
    return replace(
        state,
        job_status="done",
        error_code="",
        history_count=min(state.history_count + 1, cap),
    )


def fail_upload(state: WorkflowState, error_code: str) -> WorkflowState:
    """Transition an active upload to error while preserving user selection."""
    if state.job_status != "uploading":
        raise WorkflowError("Немає активного завантаження для фіксації помилки.")
    cleaned = _require_non_empty_text(error_code, "error_code")
    return replace(
        state,
        job_status="error",
        upload_progress=0,
        error_code=cleaned,
    )


def cancel_upload(state: WorkflowState) -> WorkflowState:
    """Cancel an active upload cleanly while preserving user selection."""
    if state.job_status != "uploading":
        raise WorkflowError("Немає активного завантаження для скасування.")
    return replace(
        state,
        job_status="cancelled",
        upload_progress=0,
        error_code="",
    )


def record_link_qr(
    state: WorkflowState, max_history: int = MAX_HISTORY
) -> WorkflowState:
    """Record a link-to-QR generation in history."""
    cap = _require_whole_int(max_history, "max_history")
    if cap < 1:
        raise WorkflowError("Ліміт історії має бути не менше 1.")
    if state.job_status == "uploading":
        raise WorkflowError("Зачекайте завершення поточного завантаження PDF.")
    return replace(state, history_count=min(state.history_count + 1, cap))


def delete_history_item(state: WorkflowState) -> WorkflowState:
    """Decrement history count when an item is removed."""
    if state.history_count <= 0:
        raise WorkflowError("Історія вже порожня.")
    return replace(state, history_count=state.history_count - 1)


def clear_history_state(state: WorkflowState) -> WorkflowState:
    """Clear history count when all history items are removed."""
    if state.history_count <= 0:
        raise WorkflowError("Історія вже порожня.")
    return replace(state, history_count=0)


# ── Pure validation, normalization, filename safety & history helpers ──────


def normalize_link(raw: str) -> str:
    """Trim and normalize a URL/text payload for QR generation.

    Adds ``https://`` to bare domains like ``example.com/menu`` while keeping
    explicit schemes (``https://``, ``http://``, ``mailto:``, ``tel:``) intact.
    Does not misclassify bare email addresses (``user@example.com``) as HTTP
    Basic Auth URLs. Rejects empty strings, control chars, unsafe schemes
    (``javascript:``, ``vbscript:``, ``data:``, ``file:``), and >2048 chars.
    """
    if not isinstance(raw, str):
        raise ValidationError("Вставте посилання або текст у поле.")
    cleaned = raw.strip()
    if not cleaned:
        raise ValidationError("Поле посилання порожнє. Вставте URL, наприклад example.com.")
    if _CTRL_CHARS.search(cleaned):
        raise ValidationError("Посилання містить недопустимі керуючі символи.")
    if len(cleaned) > MAX_LINK_LENGTH:
        raise ValidationError(
            f"Посилання задовге ({len(cleaned)} символів). Максимум — {MAX_LINK_LENGTH}."
        )
    lower = cleaned.lower()
    if any(lower.startswith(scheme) for scheme in _BLOCKED_SCHEMES):
        raise ValidationError("Небезпечна схема посилання не підтримується для QR-коду.")

    if (
        "://" not in cleaned
        and " " not in cleaned
        and "." in cleaned
        and not lower.startswith(("mailto:", "tel:", "wifi:"))
    ):
        host_part = cleaned.split("/", 1)[0]
        if (
            host_part
            and "@" not in host_part
            and not host_part.startswith(".")
            and not host_part.endswith(".")
        ):
            return "https://" + cleaned
    return cleaned


def sanitize_stem(raw_name: str, fallback: str = "document") -> str:
    """Return a filesystem-safe, NFC-normalized filename stem."""
    if not isinstance(raw_name, str):
        return fallback
    cleaned = unicodedata.normalize("NFC", raw_name).strip().replace("\x00", "")
    cleaned = _FORBIDDEN_FILE_CHARS.sub("_", cleaned)
    cleaned = cleaned.replace("..", "_")
    cleaned = _WHITESPACE_RUN.sub(" ", cleaned).strip(" ._")
    if not cleaned:
        return fallback
    if len(cleaned) > MAX_FILENAME_STEM:
        cleaned = cleaned[:MAX_FILENAME_STEM].rstrip(" ._") or fallback
    return cleaned


def _norm_fs_name(name: str) -> str:
    """Normalize filenames with Unicode NFC + casefold for macOS APFS/HFS+."""
    return unicodedata.normalize("NFC", name).casefold()


def make_unique_output_name(
    prefix: str,
    raw_stem: str,
    ext: str,
    existing_names: Collection[str],
) -> str:
    """Generate a collision-free output filename (NFC + case-insensitive for macOS APFS)."""
    safe_prefix = sanitize_stem(prefix, fallback="QR")
    safe_stem = sanitize_stem(raw_stem, fallback="document")
    clean_ext = ext.lstrip(".").lower()
    if not clean_ext or not clean_ext.isalnum():
        raise ValidationError("Розширення файлу має складатися лише з літер або цифр.")

    taken = {_norm_fs_name(name) for name in existing_names if isinstance(name, str)}
    base = f"{safe_prefix}_{safe_stem}"
    candidate = f"{base}.{clean_ext}"
    if _norm_fs_name(candidate) not in taken:
        return candidate

    counter = 2
    while True:
        candidate = f"{base}_{counter}.{clean_ext}"
        if _norm_fs_name(candidate) not in taken:
            return candidate
        counter += 1


def validate_pdf_meta(
    filename: str, size_bytes: int, header_bytes: bytes
) -> tuple[bool, str]:
    """Validate that a local file is a non-empty, readable PDF within size limits."""
    if not isinstance(filename, str) or not filename.strip():
        return False, "Оберіть PDF-файл із комп'ютера або перетягніть його у вікно."
    if not filename.strip().lower().endswith(".pdf"):
        return False, "Підтримуються лише файли формату .pdf."
    if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes <= 0:
        return False, "Обраний PDF-файл порожній (0 байт). Перевірте файл і спробуйте ще раз."
    if size_bytes > MAX_PDF_BYTES:
        return (
            False,
            f"Файл перевищує ліміт {format_file_size(MAX_PDF_BYTES)}. Стисніть PDF перед завантаженням.",
        )
    if not isinstance(header_bytes, (bytes, bytearray)) or b"%PDF-" not in header_bytes[:1024]:
        return False, "Файл не має заголовка PDF (%PDF-). Можливо, він пошкоджений або має невірне розширення."
    return True, ""


def validate_folder_name(raw_name: str) -> str:
    """Validate a new Google Drive folder name."""
    if not isinstance(raw_name, str):
        raise ValidationError("Введіть назву нової папки.")
    cleaned = raw_name.strip()
    if not cleaned:
        raise ValidationError("Назва папки не може бути порожньою.")
    if cleaned in (".", ".."):
        raise ValidationError("Назва папки не може бути '.' або '..'.")
    if "/" in cleaned or "\\" in cleaned or _CTRL_CHARS.search(cleaned):
        raise ValidationError("Назва папки не може містити слеші або керуючі символи.")
    if len(cleaned) > MAX_FOLDER_NAME:
        raise ValidationError(f"Назва папки задовга (максимум {MAX_FOLDER_NAME} символів).")
    return cleaned


def upsert_history(
    items: list[dict[str, Any]],
    new_item: dict[str, Any],
    max_items: int = MAX_HISTORY,
) -> list[dict[str, Any]]:
    """Insert or move a history record to the top and enforce the retention cap."""
    cap = _require_whole_int(max_items, "max_items")
    if cap < 1:
        raise WorkflowError("Ліміт історії має бути не менше 1.")
    new_id = new_item.get("id")
    if not isinstance(new_id, str) or not new_id.strip():
        raise ValidationError("History item must have a non-empty string id")
    filtered = [entry for entry in items if entry.get("id") != new_id]
    return [dict(new_item), *filtered][:cap]


def format_file_size(size_bytes: int) -> str:
    """Format a byte size cleanly in Ukrainian units."""
    if size_bytes < 1024:
        return f"{size_bytes} Б"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} КБ"
    return f"{size_bytes / (1024 * 1024):.1f} МБ"


def estimate_pdf_pages(raw_bytes: bytes) -> int | None:
    """Best-effort dependency-free PDF page counter."""
    if not raw_bytes or b"%PDF-" not in raw_bytes[:1024]:
        return None
    count = len(_PDF_PAGE_PATTERN.findall(raw_bytes))
    return count if count > 0 else None
