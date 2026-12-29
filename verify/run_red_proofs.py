#!/usr/bin/env python3
"""100x Red-Proof Mutation Runner for PDF Drive QR.

Copies the project into isolated throwaway temp directories, plants one real
single-edit defect at a time (8 distinct bug classes), runs
``verify/verify_properties.py`` on each copy, asserts that every planted defect
is caught with a FAIL line, and saves the real failing output into
``verify/red/<id>.txt`` + updates ``verify/ledger.tsv``.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RED_DIR = ROOT / "verify" / "red"
LEDGER_PATH = ROOT / "verify" / "ledger.tsv"

MUTATIONS = [
    {
        "id": "workflow-no-double-upload",
        "kind": "precondition",
        "property": "start_upload refuses concurrent/double upload when job_status is already uploading",
        "covers": "src/pdf_drive_qr/core/workflow.py",
        "level": "exhaustive",
        "file": "src/pdf_drive_qr/core/workflow.py",
        "find": '    if state.job_status == "uploading":\n        raise WorkflowError("Завантаження вже виконується. Зачекайте завершення або скасуйте його.")',
        "replace": '    if False and state.job_status == "uploading":\n        raise WorkflowError("Завантаження вже виконується. Зачекайте завершення або скасуйте його.")',
        "why": "Disable double-upload precondition guard",
    },
    {
        "id": "workflow-progress-whole-int",
        "kind": "invariant",
        "property": "advance_progress rejects fractions, booleans, negative, backwards, and >100 values",
        "covers": "src/pdf_drive_qr/core/workflow.py",
        "level": "exhaustive",
        "file": "src/pdf_drive_qr/core/workflow.py",
        "find": '    if isinstance(value, bool) or not isinstance(value, int):\n        raise WorkflowError(f"Поле {field} має бути цілим числом.")',
        "replace": '    if False:\n        raise WorkflowError(f"Поле {field} має бути цілим числом.")',
        "why": "Remove whole-integer type check (100x issue #26 class defect)",
    },
    {
        "id": "workflow-refuses-throw-not-noop",
        "kind": "precondition",
        "property": "disconnect raises WorkflowError instead of silently returning state when upload is active",
        "covers": "src/pdf_drive_qr/core/workflow.py",
        "level": "exhaustive",
        "file": "src/pdf_drive_qr/core/workflow.py",
        "find": '    if state.job_status == "uploading":\n        raise WorkflowError("Не можна вийти з Google Drive під час активного завантаження.")',
        "replace": '    if state.job_status == "uploading":\n        return state',
        "why": "Turn refusal into silent no-op return",
    },
    {
        "id": "workflow-monotonic-progress",
        "kind": "postcondition",
        "property": "advance_progress moves upload_progress monotonically forward only",
        "covers": "src/pdf_drive_qr/core/workflow.py",
        "level": "exhaustive",
        "file": "src/pdf_drive_qr/core/workflow.py",
        "find": '    if value < state.upload_progress:\n        raise WorkflowError("Прогрес завантаження не може зменшуватися.")',
        "replace": '    if False and value < state.upload_progress:\n        raise WorkflowError("Прогрес завантаження не може зменшуватися.")',
        "why": "Allow progress to regress backwards",
    },
    {
        "id": "workflow-frame-complete-upload",
        "kind": "postcondition",
        "property": "complete_upload preserves all untouched fields including auth and selected_folder_id",
        "covers": "src/pdf_drive_qr/core/workflow.py",
        "level": "exhaustive",
        "file": "src/pdf_drive_qr/core/workflow.py",
        "find": '    return replace(\n        state,\n        job_status="done",\n        error_code="",\n        history_count=min(state.history_count + 1, cap),\n    )',
        "replace": '    return replace(\n        state,\n        auth="disconnected",\n        job_status="done",\n        error_code="",\n        history_count=min(state.history_count + 1, cap),\n    )',
        "why": "Mutate untouched auth field inside complete_upload",
    },
    {
        "id": "filename-nfc-case-insensitive-unique",
        "kind": "invariant",
        "property": "make_unique_output_name never collides across Unicode NFC/NFD or case differences on macOS APFS",
        "covers": "src/pdf_drive_qr/core/workflow.py",
        "level": "sampled",
        "file": "src/pdf_drive_qr/core/workflow.py",
        "find": 'def _norm_fs_name(name: str) -> str:\n    """Normalize filenames with Unicode NFC + casefold for macOS APFS/HFS+."""\n    return unicodedata.normalize("NFC", name).casefold()',
        "replace": 'def _norm_fs_name(name: str) -> str:\n    """Broken: no NFC normalization."""\n    return name.lower()',
        "why": "Remove macOS APFS Unicode NFC/NFD normalization",
    },
    {
        "id": "qr-high-contrast-guard",
        "kind": "invariant",
        "property": "QR engine enforces >=7:1 scanning contrast on both PNG and SVG outputs",
        "covers": "src/pdf_drive_qr/core/qr_engine.py",
        "level": "sampled",
        "file": "src/pdf_drive_qr/core/qr_engine.py",
        "find": '    if contrast_ratio(ink, bg) < 7.0:\n        raise ValueError("QR ink/background contrast must be at least 7:1 for reliable scanning")',
        "replace": '    if False and contrast_ratio(ink, bg) < 7.0:\n        raise ValueError("QR ink/background contrast must be at least 7:1 for reliable scanning")',
        "why": "Remove minimum QR contrast enforcement",
    },
    {
        "id": "qr-svg-xml-control-char-sanitization",
        "kind": "invariant",
        "property": "QR SVG output strips XML-illegal control characters and parses cleanly as XML 1.0",
        "covers": "src/pdf_drive_qr/core/qr_engine.py",
        "level": "sampled",
        "file": "src/pdf_drive_qr/core/qr_engine.py",
        "find": '    cleaned = _XML_ILLEGAL_CHARS.sub("", text)',
        "replace": '    cleaned = text',
        "why": "Allow XML-illegal control characters into SVG caption",
    },
]


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _verify_ledger_hashes() -> bool:
    if not LEDGER_PATH.is_file():
        print("FAIL  verify/ledger.tsv not found", file=sys.stderr)
        return False
    rows = [line.split("\t") for line in LEDGER_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(rows) < 2:
        print("FAIL  verify/ledger.tsv is empty", file=sys.stderr)
        return False
    ok = True
    for row in rows[1:]:
        row_id, _kind, _prop, covers, recorded_hash, _cmd, _lvl, red_rel, status = row[:9]
        actual_hash = _sha256_file(ROOT / covers)
        if actual_hash != recorded_hash:
            print(f"FAIL  stale ledger row {row_id}: recorded={recorded_hash} actual={actual_hash}", file=sys.stderr)
            ok = False
        if status != "holds":
            print(f"FAIL  ledger row {row_id} has status={status}", file=sys.stderr)
            ok = False
        if not (ROOT / red_rel).is_file():
            print(f"FAIL  missing red-proof file {red_rel} for {row_id}", file=sys.stderr)
            ok = False
    return ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="100x red-proof mutation verifier")
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Verify all mutations and ledger hashes without rewriting verify/red or verify/ledger.tsv",
    )
    args = parser.parse_args(argv)

    clean = subprocess.run(
        [sys.executable, str(ROOT / "verify" / "verify_properties.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    if clean.returncode != 0:
        print("Clean verification failed before mutation testing!", file=sys.stderr)
        print(clean.stdout, clean.stderr, file=sys.stderr)
        return 1

    if not args.check_only:
        if RED_DIR.exists():
            for old in RED_DIR.glob("*.txt"):
                old.unlink(missing_ok=True)
        RED_DIR.mkdir(parents=True, exist_ok=True)

    killed = 0
    survived = 0
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ledger_rows: list[str] = [
        "\t".join(["id", "kind", "property", "covers", "covers_hash", "command", "level", "red", "status", "checked_at"])
    ]

    for m in MUTATIONS:
        with tempfile.TemporaryDirectory(prefix="pdf_drive_qr_mut_") as tmp_str:
            tmp = Path(tmp_str)
            shutil.copytree(ROOT / "src", tmp / "src")
            shutil.copytree(ROOT / "verify", tmp / "verify", ignore=shutil.ignore_patterns("red"))

            target = tmp / m["file"]
            original = target.read_text(encoding="utf-8")
            if m["find"] not in original:
                print(f"ERROR: mutation snippet not found for {m['id']}", file=sys.stderr)
                return 2
            target.write_text(original.replace(m["find"], m["replace"], 1), encoding="utf-8")

            res = subprocess.run(
                [sys.executable, str(tmp / "verify" / "verify_properties.py")],
                capture_output=True,
                text=True,
                check=False,
            )
            combined = (res.stdout + "\n" + res.stderr).strip()
            has_fail = "FAIL " in combined or "FAIL\t" in combined
            caught = res.returncode != 0 and has_fail
            if caught:
                killed += 1
                if not args.check_only:
                    red_file = RED_DIR / f"{m['id']}.txt"
                    digest = hashlib.sha256(combined.encode("utf-8")).hexdigest()[:16]
                    header = (
                        f"# red-proof: {m['id']}\n"
                        f"# command: python3 verify/verify_properties.py\n"
                        f"# defect: {m['why']} ({m['file']})\n"
                        f"# exit_code: {res.returncode}\n"
                        f"# digest: {digest}\n\n"
                    )
                    red_file.write_text(header + combined + "\n", encoding="utf-8")
                print(f"KILLED    {m['id']}  ({m['why']})")
            else:
                survived += 1
                print(f"SURVIVED  {m['id']}  ({m['why']})")

            covers_hash = _sha256_file(ROOT / m["covers"])
            ledger_rows.append(
                "\t".join(
                    [
                        m["id"],
                        m["kind"],
                        m["property"],
                        m["covers"],
                        covers_hash,
                        "python3 verify/verify_properties.py",
                        m["level"],
                        f"verify/red/{m['id']}.txt",
                        "holds" if caught else "unproven",
                        now_iso,
                    ]
                )
            )

    if not args.check_only:
        LEDGER_PATH.write_text("\n".join(ledger_rows) + "\n", encoding="utf-8")
    elif not _verify_ledger_hashes():
        return 1

    print("-" * 72)
    print(f"Mutation red-proof score: {killed} of {len(MUTATIONS)} killed, {survived} survived ({100 * killed // len(MUTATIONS)}%)")
    return 0 if survived == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
