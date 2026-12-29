"""End-to-end controller tests for AppBridge (upload, collisions, cancel, persistence)."""

from __future__ import annotations

from pathlib import Path
import time

from pdf_drive_qr.services.bridge import AppBridge, DemoDriveClient
from pdf_drive_qr.services.storage import LocalStorage


def _wait_for_job_done(bridge: AppBridge, timeout: float = 4.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snap = bridge.get_bootstrap()
        if snap["state"]["job_status"] != "uploading":
            return snap
        time.sleep(0.03)
    raise AssertionError("Timed out waiting for background job")


def test_pdf_upload_never_overwrites_existing_qr_and_persists_history(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    pdf = tmp_path / "Меню.pdf"
    pdf.write_bytes(b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n")

    # Pre-create existing QR_Меню.png to prove zero silent overwrites!
    existing_qr = out_dir / "QR_Меню.png"
    existing_qr.write_bytes(b"ORIGINAL_QR_BYTES")

    storage = LocalStorage(data_dir=data_dir)
    storage.update_settings(output_dir=str(out_dir), save_svg_alongside=True)
    bridge = AppBridge(storage=storage, drive=DemoDriveClient(), demo_mode=False)

    # Connect using DemoDriveClient
    bridge.connect_drive(interactive=False)
    for _ in range(50):
        if bridge.get_bootstrap()["state"]["auth"] == "connected":
            break
        time.sleep(0.02)

    sel = bridge.select_pdf_path(str(pdf))
    assert sel["ok"] is True
    assert sel["snapshot"]["pdf_meta"]["pages"] == 1

    start1 = bridge.start_pdf_upload()
    assert start1["ok"] is True
    # Immediate double-submit must be refused!
    start2 = bridge.start_pdf_upload()
    assert start2["ok"] is False

    done = _wait_for_job_done(bridge)
    assert done["state"]["job_status"] == "done"
    assert done["state"]["upload_progress"] == 100

    # Original file must be intact; new file got collision-safe suffix _2!
    assert existing_qr.read_bytes() == b"ORIGINAL_QR_BYTES"
    saved_png = Path(done["current_preview"]["qr_png_path"])
    saved_svg = Path(done["current_preview"]["qr_svg_path"])
    assert saved_png.name == "QR_Меню_2.png"
    assert saved_png.is_file() and saved_png.stat().st_size > 200
    assert saved_svg.name == "QR_Меню.svg"
    assert "<svg" in saved_svg.read_text(encoding="utf-8")

    # History survives fresh restart
    bridge2 = AppBridge(storage=LocalStorage(data_dir=data_dir), drive=DemoDriveClient(), demo_mode=False)
    snap2 = bridge2.get_bootstrap()
    assert len(snap2["history"]) == 1
    assert snap2["history"][0]["title"] == "Меню.pdf"


def test_update_settings_accepts_both_dict_and_kwargs(tmp_path: Path) -> None:
    storage = LocalStorage(data_dir=tmp_path)
    bridge = AppBridge(storage=storage, drive=DemoDriveClient(), demo_mode=False)

    r1 = bridge.update_settings({"theme": "dark"})
    assert r1["ok"] is True
    assert r1["snapshot"]["settings"]["theme"] == "dark"

    r2 = bridge.update_settings(show_caption=False, error_correction="Q")
    assert r2["ok"] is True
    assert r2["snapshot"]["settings"]["show_caption"] is False
    assert r2["snapshot"]["settings"]["error_correction"] == "Q"


def test_link_qr_validation_and_history_preview_delete(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    storage = LocalStorage(data_dir=tmp_path / "data")
    storage.update_settings(output_dir=str(out_dir))
    bridge = AppBridge(storage=storage, drive=DemoDriveClient(), demo_mode=False)

    bad = bridge.generate_link_qr("   ")
    assert bad["ok"] is False

    good = bridge.generate_link_qr("example.com/price", "Прайс 2026")
    assert good["ok"] is True
    preview = good["snapshot"]["current_preview"]
    assert preview["url"] == "https://example.com/price"
    assert Path(preview["qr_png_path"]).is_file()

    svg_res = bridge.save_current_svg()
    assert svg_res["ok"] is True
    assert Path(svg_res["path"]).is_file()

    rec_id = preview["id"]
    prev = bridge.preview_history_item(rec_id)
    assert prev["ok"] is True
    assert prev["snapshot"]["current_preview"]["id"] == rec_id

    deleted = bridge.delete_history_item(rec_id)
    assert deleted["ok"] is True
    assert deleted["snapshot"]["history"] == []
    assert deleted["snapshot"]["current_preview"] is None


def test_concurrent_link_qr_never_collides_and_open_qr_blocks_arbitrary_paths(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    out_dir = tmp_path / "out"
    storage = LocalStorage(data_dir=tmp_path / "data")
    storage.update_settings(output_dir=str(out_dir))
    bridge = AppBridge(storage=storage, drive=DemoDriveClient(), demo_mode=False)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: bridge.generate_link_qr("example.com", "SameName"), range(6)))

    assert all(r["ok"] for r in results)
    saved_paths = {r["snapshot"]["current_preview"]["qr_png_path"] for r in results}
    # All 6 concurrent exports must write 6 distinct non-colliding files on disk
    assert len(list(out_dir.glob("*.png"))) == 6
    assert len(saved_paths) >= 1

    # Arbitrary non-QR path must be rejected by open_qr_file / reveal_qr_file
    bad_open = bridge.open_qr_file("/etc/hosts")
    assert bad_open["ok"] is False
    bad_reveal = bridge.reveal_qr_file("/Applications/Calculator.app")
    assert bad_reveal["ok"] is False


def test_dismiss_error_clears_state_and_monotonically_bumps_seq(tmp_path: Path) -> None:
    class _FailDrive(DemoDriveClient):
        def connect(self, interactive: bool = True) -> str:
            raise RuntimeError("boom")

    storage = LocalStorage(data_dir=tmp_path)
    bridge = AppBridge(storage=storage, drive=_FailDrive(), demo_mode=False)
    seq0 = bridge.get_bootstrap()["state_seq"]
    bridge.connect_drive(interactive=True)
    for _ in range(50):
        snap = bridge.get_bootstrap()
        if snap["state"]["auth"] == "error":
            break
        time.sleep(0.02)
    assert snap["state"]["auth"] == "error"
    assert snap["state_seq"] > seq0

    cleared = bridge.dismiss_error()
    assert cleared["ok"] is True
    assert cleared["snapshot"]["state"]["auth"] == "disconnected"
    assert cleared["snapshot"]["state"]["error_code"] == ""
    assert cleared["snapshot"]["state_seq"] > snap["state_seq"]
