"""Unit and whole-result tests for pure workflow state machine & validators."""

from __future__ import annotations

import pytest

from pdf_drive_qr.core.workflow import (
    MAX_LINK_LENGTH,
    MAX_PDF_BYTES,
    ValidationError,
    WorkflowError,
    WorkflowState,
    advance_progress,
    cancel_upload,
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
    initial_state,
    make_unique_output_name,
    normalize_link,
    record_link_qr,
    sanitize_stem,
    select_folder,
    select_pdf,
    start_upload,
    upsert_history,
    validate_folder_name,
    validate_pdf_meta,
)


def test_full_happy_path_whole_result() -> None:
    s0 = initial_state()
    s1 = connect_start(s0)
    s2 = connect_ok(s1, "user@example.com")
    s3 = select_folder(s2, "fld-123", "Каталоги")
    s4 = select_pdf(s3, "/tmp/Menu 2026.pdf")
    s5 = start_upload(s4)
    s6 = advance_progress(s5, 50)
    s7 = advance_progress(s6, 100)
    s8 = complete_upload(s7, max_history=10)

    assert s8 == WorkflowState(
        auth="connected",
        account_email="user@example.com",
        job_status="done",
        upload_progress=100,
        selected_pdf="/tmp/Menu 2026.pdf",
        selected_folder_id="fld-123",
        selected_folder_name="Каталоги",
        active_job_id=1,
        error_code="",
        history_count=1,
    )


def test_double_upload_is_refused() -> None:
    s = select_pdf(connect_ok(connect_start(initial_state()), "a@b.com"), "/tmp/a.pdf")
    s = start_upload(s)
    with pytest.raises(WorkflowError):
        start_upload(s)


def test_progress_rejects_fractional_bool_negative_backwards_overflow() -> None:
    s = start_upload(select_pdf(connect_ok(connect_start(initial_state()), "a@b.com"), "/tmp/a.pdf"))
    s = advance_progress(s, 40)
    for bad in (-1, 39, 40.5, 101, True, False, "50", None):
        with pytest.raises(WorkflowError):
            advance_progress(s, bad)  # type: ignore[arg-type]


def test_fail_and_cancel_preserve_selected_pdf_and_auth() -> None:
    base = start_upload(select_pdf(connect_ok(connect_start(initial_state()), "a@b.com"), "/tmp/doc.pdf"))
    failed = fail_upload(base, "network_error")
    assert failed.job_status == "error"
    assert failed.upload_progress == 0
    assert failed.selected_pdf == "/tmp/doc.pdf"
    assert failed.auth == "connected"
    assert failed.error_code == "network_error"

    cancelled = cancel_upload(base)
    assert cancelled.job_status == "cancelled"
    assert cancelled.upload_progress == 0
    assert cancelled.selected_pdf == "/tmp/doc.pdf"
    assert cancelled.auth == "connected"
    assert cancelled.error_code == ""


def test_fail_upload_then_disconnect_then_reconnect_keeps_error_invariant() -> None:
    s = start_upload(select_pdf(connect_ok(connect_start(initial_state()), "a@b.com"), "/tmp/doc.pdf"))
    s = fail_upload(s, "net_err")
    s = disconnect(s)
    assert s.job_status == "idle"
    assert s.error_code == ""
    s = connect_start(s)
    assert s.auth == "connecting"
    assert s.job_status == "idle"
    assert s.error_code == ""


def test_disconnect_refused_during_upload() -> None:
    s = start_upload(select_pdf(connect_ok(connect_start(initial_state()), "a@b.com"), "/tmp/doc.pdf"))
    with pytest.raises(WorkflowError):
        disconnect(s)


def test_connect_fail_and_retry() -> None:
    s = connect_fail(connect_start(initial_state()), "oauth_cancelled")
    assert s.auth == "error"
    assert s.error_code == "oauth_cancelled"
    s2 = connect_ok(connect_start(s), "ok@example.com")
    assert s2.auth == "connected"
    assert s2.error_code == ""


def test_history_bounds_and_delete() -> None:
    s = record_link_qr(record_link_qr(initial_state(), max_history=1), max_history=1)
    assert s.history_count == 1
    s = delete_history_item(s)
    assert s.history_count == 0
    with pytest.raises(WorkflowError):
        delete_history_item(s)


def test_clear_pdf_and_select_non_pdf_refusal() -> None:
    s = initial_state()
    with pytest.raises(WorkflowError):
        select_pdf(s, "/tmp/image.png")
    with pytest.raises(WorkflowError):
        clear_pdf(s)
    s2 = clear_pdf(select_pdf(s, "/tmp/report.PDF"))
    assert s2.selected_pdf == ""


def test_normalize_link_rules() -> None:
    assert normalize_link("example.com/menu") == "https://example.com/menu"
    assert normalize_link("  https://drive.google.com/file/d/123  ") == "https://drive.google.com/file/d/123"
    assert normalize_link("mailto:hello@example.com") == "mailto:hello@example.com"
    assert normalize_link("tel:+380501234567") == "tel:+380501234567"
    assert normalize_link("user@example.com") == "user@example.com"
    assert normalize_link("Plain text note") == "Plain text note"

    for bad in ("", "   ", "javascript:alert(1)", "DATA:text/html,hi", "file:///etc/passwd", "http://a.com\nfoo", "a" * (MAX_LINK_LENGTH + 1)):
        with pytest.raises(ValidationError):
            normalize_link(bad)


def test_sanitize_stem_and_collision_safe_names() -> None:
    assert sanitize_stem("../../etc/passwd") == "etc_passwd"
    assert sanitize_stem("Меню Весна 2026: фінал?") == "Меню Весна 2026_ фінал"
    assert sanitize_stem("...") == "document"

    existing = ["QR_Menu.png", "qr_menu_2.PNG"]
    # Case-insensitive + Unicode NFC/NFD collision avoidance for macOS APFS!
    assert make_unique_output_name("QR", "menu", "png", existing) == "QR_menu_3.png"
    import unicodedata
    nfd_existing = [unicodedata.normalize("NFD", "QR_Київ.png")]
    assert make_unique_output_name("QR", unicodedata.normalize("NFC", "Київ"), "png", nfd_existing) == "QR_Київ_2.png"
    assert make_unique_output_name("QR", "Каталог", "svg", []) == "QR_Каталог.svg"


def test_validate_pdf_meta_and_page_count() -> None:
    pdf_bytes = b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n2 0 obj << /Type /Page >> endobj\n"
    ok, msg = validate_pdf_meta("contract.pdf", len(pdf_bytes), pdf_bytes)
    assert ok and msg == ""
    assert estimate_pdf_pages(pdf_bytes) == 2

    assert validate_pdf_meta("notes.txt", 10, pdf_bytes)[0] is False
    assert validate_pdf_meta("empty.pdf", 0, b"")[0] is False
    assert validate_pdf_meta("huge.pdf", MAX_PDF_BYTES + 1, pdf_bytes)[0] is False
    assert validate_pdf_meta("fake.pdf", 20, b"NOT A PDF HEADER")[0] is False


def test_validate_folder_name() -> None:
    assert validate_folder_name("  Клієнти 2026  ") == "Клієнти 2026"
    for bad in ("", "   ", ".", "..", "a/b", "a\\b", "x\x00y", "a" * 121):
        with pytest.raises(ValidationError):
            validate_folder_name(bad)


def test_upsert_history_dedupes_and_caps() -> None:
    items = [{"id": "1", "t": "a"}, {"id": "2", "t": "b"}]
    updated = upsert_history(items, {"id": "2", "t": "b-new"}, max_items=2)
    assert [i["id"] for i in updated] == ["2", "1"]
    assert updated[0]["t"] == "b-new"
    capped = upsert_history(updated, {"id": "3", "t": "c"}, max_items=2)
    assert [i["id"] for i in capped] == ["3", "2"]


def test_format_file_size() -> None:
    assert format_file_size(512) == "512 Б"
    assert format_file_size(2048) == "2.0 КБ"
    assert format_file_size(5 * 1024 * 1024) == "5.0 МБ"
