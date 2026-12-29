#!/usr/bin/env python3
"""100x Explicit-State Formal Property Verifier for PDF Drive QR.

Calls the REAL Python pure core functions in ``pdf_drive_qr.core.workflow`` and
``pdf_drive_qr.core.qr_engine`` directly as transitions, checking all six 100x
property classes:
  1. State          — WorkflowState shape & types
  2. Transitions    — All 16 workflow actions with valid + invalid boundary probes
  3. Preconditions  — guard:<step> with refuses='throw' (silent no-op = FAIL)
  4. Postconditions — per-field clauses + strict frame conditions + pinned:<step>
  5. Invariants     — verified across every reachable state
  6. Liveness       — strong-fairness reachability from connecting, uploading, and ready states

Also verifies NFC/NFD collision-free filenames, link safety, WCAG QR contrast,
full 4-module quiet zone preservation, and strict XML 1.0 SVG parsing.
Exits 0 iff all checks pass; exits 1 with explicit ``FAIL`` lines otherwise.
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys
from typing import Any, Callable
import unicodedata
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pdf_drive_qr.core.qr_engine import (  # noqa: E402
    QR_BG_HEX,
    QR_CAPTION_HEX,
    QR_INK_HEX,
    QRRenderOptions,
    contrast_ratio,
    generate_qr_image,
    generate_qr_png_bytes,
    generate_qr_svg,
)
from pdf_drive_qr.core.workflow import (  # noqa: E402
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
    fail_upload,
    hydrate_state,
    initial_state,
    make_unique_output_name,
    normalize_link,
    record_link_qr,
    reset_error,
    select_folder,
    select_pdf,
    start_upload,
)

MAX_HISTORY_MODEL = 2
MAX_JOB_ID_MODEL = 2
MAX_STATES = 50_000


def _state_key(s: WorkflowState) -> str:
    return json.dumps(asdict(s), sort_keys=True)


def _is_whole_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _check_invariants(s: WorkflowState) -> list[str]:
    errs: list[str] = []
    if not _is_whole_int(s.upload_progress) or not (0 <= s.upload_progress <= 100):
        errs.append(f"progress-in-bounds broke: {s.upload_progress!r}")
    if s.job_status == "uploading" and (s.auth != "connected" or not s.selected_pdf):
        errs.append(f"uploading-requires-connected-and-pdf broke: auth={s.auth}, pdf={s.selected_pdf!r}")
    if s.job_status == "error" and not s.error_code:
        errs.append("error-requires-code broke: job_status=='error' with empty error_code")
    if s.auth == "error" and not s.error_code:
        errs.append("auth-error-requires-code broke: auth=='error' with empty error_code")
    if not (0 <= s.history_count <= MAX_HISTORY_MODEL):
        errs.append(f"history-in-bounds broke: {s.history_count}")
    if s.auth == "connected" and "@" not in s.account_email:
        errs.append(f"connected-has-email broke: {s.account_email!r}")
    if s.job_status in ("idle", "error", "cancelled") and s.upload_progress != 0:
        errs.append(f"non-uploading-progress-zero broke: status={s.job_status}, pct={s.upload_progress}")
    return errs


def verify_workflow_model() -> tuple[bool, list[str], dict[str, Any]]:
    """Exhaustive explicit-state check over the real workflow state machine."""
    lines: list[str] = []
    failures: list[str] = []

    actions: list[dict[str, Any]] = [
        {
            "name": "connect_start",
            "params": [None],
            "changes": {"auth", "job_status", "error_code"},
            "pre": lambda s, _: s.job_status != "uploading" and s.auth in ("disconnected", "error"),
            "apply": lambda s, _: connect_start(s),
            "post": [
                lambda b, a, _: a.auth == "connecting" or "auth must become connecting",
                lambda b, a, _: a.job_status == ("idle" if b.job_status == "error" else b.job_status) or "stale job error clears on connect_start",
                lambda b, a, _: a.error_code == "" or "error_code must clear on connect_start",
            ],
        },
        {
            "name": "connect_ok",
            "params": ["u@a.com", "", "not-an-email"],
            "changes": {"auth", "account_email", "error_code"},
            "pre": lambda s, p: s.auth == "connecting" and isinstance(p, str) and "@" in p and " " not in p.strip() and bool(p.strip()),
            "apply": lambda s, p: connect_ok(s, p),
            "post": [
                lambda b, a, p: a.auth == "connected" or "auth must become connected",
                lambda b, a, p: a.account_email == p.strip() or "account_email must match email",
                lambda b, a, _: a.error_code == "" or "error_code must clear on connect_ok",
            ],
        },
        {
            "name": "connect_fail",
            "params": ["oauth_err", ""],
            "changes": {"auth", "account_email", "error_code"},
            "pre": lambda s, p: s.auth == "connecting" and isinstance(p, str) and bool(p.strip()),
            "apply": lambda s, p: connect_fail(s, p),
            "post": [
                lambda b, a, _: a.auth == "error" or "auth must become error",
                lambda b, a, _: a.account_email == "" or "account_email must clear",
                lambda b, a, p: a.error_code == p.strip() or "error_code must record failure",
            ],
        },
        {
            "name": "disconnect",
            "params": [None],
            "changes": {"auth", "account_email", "job_status", "selected_folder_id", "selected_folder_name", "error_code"},
            "pre": lambda s, _: s.job_status != "uploading" and s.auth in ("connected", "error"),
            "apply": lambda s, _: disconnect(s),
            "post": [
                lambda b, a, _: a.auth == "disconnected" or "auth must become disconnected",
                lambda b, a, _: a.account_email == "" or "account_email must clear",
                lambda b, a, _: a.job_status == ("idle" if b.job_status == "error" else b.job_status) or "stale job error clears on disconnect",
                lambda b, a, _: a.selected_folder_id == "root" or "folder id resets to root",
                lambda b, a, _: a.selected_folder_name == "Мій диск" or "folder name resets to root",
                lambda b, a, _: a.error_code == "" or "error_code must clear on disconnect",
            ],
        },
        {
            "name": "reset_error",
            "params": [None],
            "changes": {"auth", "job_status", "error_code"},
            "pre": lambda s, _: s.auth == "error" or s.job_status == "error",
            "apply": lambda s, _: reset_error(s),
            "post": [
                lambda b, a, _: a.auth == ("disconnected" if b.auth == "error" else b.auth) or "auth error clears to disconnected",
                lambda b, a, _: a.job_status == ("idle" if b.job_status == "error" else b.job_status) or "job error clears to idle",
                lambda b, a, _: a.error_code == "" or "error_code must clear on reset_error",
            ],
        },
        {
            "name": "select_pdf",
            "params": ["/a.pdf", "/bad.txt", ""],
            "changes": {"selected_pdf", "job_status", "upload_progress", "error_code"},
            "pre": lambda s, p: s.job_status != "uploading" and isinstance(p, str) and p.strip().lower().endswith(".pdf"),
            "apply": lambda s, p: select_pdf(s, p),
            "post": [
                lambda b, a, p: a.selected_pdf == p.strip() or "selected_pdf must update",
                lambda b, a, _: a.job_status == "idle" or "job_status resets to idle",
                lambda b, a, _: a.upload_progress == 0 or "upload_progress resets to 0",
                lambda b, a, _: a.error_code == ("" if b.auth != "error" else b.error_code) or "error_code mismatch on select_pdf",
            ],
        },
        {
            "name": "clear_pdf",
            "params": [None],
            "changes": {"selected_pdf", "job_status", "upload_progress", "error_code"},
            "pre": lambda s, _: s.job_status != "uploading" and bool(s.selected_pdf),
            "apply": lambda s, _: clear_pdf(s),
            "post": [
                lambda b, a, _: a.selected_pdf == "" or "selected_pdf must clear",
                lambda b, a, _: a.job_status == "idle" or "job_status resets to idle",
                lambda b, a, _: a.upload_progress == 0 or "upload_progress resets to 0",
                lambda b, a, _: a.error_code == ("" if b.auth != "error" else b.error_code) or "error_code mismatch on clear_pdf",
            ],
        },
        {
            "name": "select_folder",
            "params": [("fld1", "Work"), ("", "Work"), ("fld1", "")],
            "changes": {"selected_folder_id", "selected_folder_name"},
            "pre": lambda s, p: s.auth == "connected" and s.job_status != "uploading" and bool(p[0].strip()) and bool(p[1].strip()),
            "apply": lambda s, p: select_folder(s, p[0], p[1]),
            "post": [
                lambda b, a, p: a.selected_folder_id == p[0].strip() or "folder_id must update",
                lambda b, a, p: a.selected_folder_name == p[1].strip() or "folder_name must update",
            ],
        },
        {
            "name": "start_upload",
            "params": [None],
            "changes": {"job_status", "upload_progress", "active_job_id", "error_code"},
            "pre": lambda s, _: s.auth == "connected" and s.job_status != "uploading" and bool(s.selected_pdf) and s.active_job_id < MAX_JOB_ID_MODEL,
            "code_pre": lambda s, _: s.auth == "connected" and s.job_status != "uploading" and bool(s.selected_pdf),
            "apply": lambda s, _: start_upload(s),
            "post": [
                lambda b, a, _: a.job_status == "uploading" or "job_status must become uploading",
                lambda b, a, _: a.upload_progress == 0 or "upload_progress must start at 0",
                lambda b, a, _: a.active_job_id == b.active_job_id + 1 or "active_job_id must increment by 1",
                lambda b, a, _: a.error_code == "" or "error_code must clear on start_upload",
            ],
        },
        {
            "name": "advance_progress",
            "params": [-1, 0, 0.5, 50, 100, 101, True, None],
            "changes": {"upload_progress"},
            "pre": lambda s, p: s.job_status == "uploading" and _is_whole_int(p) and s.upload_progress <= p <= 100,
            "apply": lambda s, p: advance_progress(s, p),
            "post": [
                lambda b, a, p: a.upload_progress == p or "upload_progress must equal pct",
            ],
        },
        {
            "name": "complete_upload",
            "params": [None],
            "changes": {"job_status", "error_code", "history_count"},
            "pre": lambda s, _: s.job_status == "uploading" and s.upload_progress == 100,
            "apply": lambda s, _: complete_upload(s, max_history=MAX_HISTORY_MODEL),
            "post": [
                lambda b, a, _: a.job_status == "done" or "job_status must become done",
                lambda b, a, _: a.error_code == "" or "error_code must be empty",
                lambda b, a, _: a.history_count == min(b.history_count + 1, MAX_HISTORY_MODEL) or "history_count must increment within cap",
            ],
        },
        {
            "name": "fail_upload",
            "params": ["net_err", ""],
            "changes": {"job_status", "upload_progress", "error_code"},
            "pre": lambda s, p: s.job_status == "uploading" and isinstance(p, str) and bool(p.strip()),
            "apply": lambda s, p: fail_upload(s, p),
            "post": [
                lambda b, a, _: a.job_status == "error" or "job_status must become error",
                lambda b, a, _: a.upload_progress == 0 or "upload_progress must reset to 0",
                lambda b, a, p: a.error_code == p.strip() or "error_code must match failure",
            ],
        },
        {
            "name": "cancel_upload",
            "params": [None],
            "changes": {"job_status", "upload_progress", "error_code"},
            "pre": lambda s, _: s.job_status == "uploading",
            "apply": lambda s, _: cancel_upload(s),
            "post": [
                lambda b, a, _: a.job_status == "cancelled" or "job_status must become cancelled",
                lambda b, a, _: a.upload_progress == 0 or "upload_progress must reset to 0",
                lambda b, a, _: a.error_code == "" or "error_code must be empty",
            ],
        },
        {
            "name": "record_link_qr",
            "params": [None],
            "changes": {"history_count"},
            "pre": lambda s, _: s.job_status != "uploading",
            "apply": lambda s, _: record_link_qr(s, max_history=MAX_HISTORY_MODEL),
            "post": [
                lambda b, a, _: a.history_count == min(b.history_count + 1, MAX_HISTORY_MODEL) or "history_count must increment within cap",
            ],
        },
        {
            "name": "delete_history_item",
            "params": [None],
            "changes": {"history_count"},
            "pre": lambda s, _: s.history_count > 0,
            "apply": lambda s, _: delete_history_item(s),
            "post": [
                lambda b, a, _: a.history_count == b.history_count - 1 or "history_count must decrement by 1",
            ],
        },
        {
            "name": "clear_history_state",
            "params": [None],
            "changes": {"history_count"},
            "pre": lambda s, _: s.history_count > 0,
            "apply": lambda s, _: clear_history_state(s),
            "post": [
                lambda b, a, _: a.history_count == 0 or "history_count must reset to 0",
            ],
        },
    ]

    # Verify hydrate_state clamps out-of-range persisted counts safely
    hydrated = hydrate_state(folder_id="", folder_name="", history_count=999, max_history=MAX_HISTORY_MODEL)
    if _check_invariants(hydrated) or hydrated.history_count != MAX_HISTORY_MODEL:
        failures.append(f"FAIL  hydrate_state  violated invariants: {hydrated}")

    start = initial_state()
    start_k = _state_key(start)
    visited: dict[str, WorkflowState] = {start_k: start}
    graph: dict[str, set[str]] = {start_k: set()}
    queue: deque[str] = deque([start_k])

    action_hits: dict[str, int] = {a["name"]: 0 for a in actions}
    guard_failures: dict[str, str] = {}
    post_failures: dict[str, str] = {}
    frame_failures: dict[str, str] = {}
    pinned_failures: dict[str, str] = {}
    inv_failures: list[str] = []
    transitions_checked = 0
    bounded = False

    numeric_seen = {"zero": False, "negative": False, "fraction": False, "past_limit": False}

    while queue:
        if len(visited) >= MAX_STATES:
            bounded = True
            break
        sk = queue.popleft()
        state = visited[sk]

        inv_errs = _check_invariants(state)
        if inv_errs and len(inv_failures) < 5:
            inv_failures.extend(inv_errs)

        for action in actions:
            name = action["name"]
            pre_fn: Callable[[WorkflowState, Any], bool] = action["pre"]
            code_pre_fn = action.get("code_pre", pre_fn)
            apply_fn = action["apply"]
            post_clauses = action["post"]
            allowed_changes: set[str] = action["changes"]

            for param in action["params"]:
                transitions_checked += 1
                model_allows = pre_fn(state, param)
                code_should_allow = code_pre_fn(state, param)

                if name == "advance_progress" and state.job_status == "uploading":
                    if param == 0 and not isinstance(param, bool):
                        numeric_seen["zero"] = True
                    elif isinstance(param, (int, float)) and not isinstance(param, bool):
                        if param < 0:
                            numeric_seen["negative"] = True
                        elif not float(param).is_integer():
                            numeric_seen["fraction"] = True
                        elif param > 100:
                            numeric_seen["past_limit"] = True

                threw = False
                next_state: WorkflowState | None = None
                try:
                    next_state = apply_fn(state, param)
                except WorkflowError:
                    threw = True
                except Exception as exc:
                    if name not in guard_failures:
                        guard_failures[name] = f"unexpected exception {type(exc).__name__}: {exc} on param={param!r}"
                    continue

                if code_should_allow and threw:
                    if name not in guard_failures:
                        guard_failures[name] = f"code refused allowed step with param={param!r} in state={state}"
                    continue
                if not code_should_allow and not threw:
                    if name not in guard_failures:
                        guard_failures[name] = f"code accepted forbidden step (or silently returned state) with param={param!r}"
                    continue
                if not model_allows or threw or next_state is None:
                    continue

                action_hits[name] += 1

                # Frame conditions: EVERY field outside `allowed_changes` MUST stay unchanged
                before_d = asdict(state)
                after_d = asdict(next_state)
                for field, new_val in after_d.items():
                    if field not in allowed_changes and new_val != before_d[field]:
                        if name not in frame_failures:
                            frame_failures[name] = (
                                f"untouched field {field!r} mutated from {before_d[field]!r} to {new_val!r}"
                            )

                # Explicit postcondition clauses
                for clause in post_clauses:
                    res = clause(state, next_state, param)
                    if res is not True:
                        if name not in post_failures:
                            post_failures[name] = f"{res} (param={param!r})"

                # Pinned check on every changed field
                if name not in pinned_failures:
                    for field, new_val in after_d.items():
                        if new_val == before_d[field]:
                            continue
                        if isinstance(new_val, int):
                            probes: list[Any] = [new_val + 1, max(0, new_val - 1) if new_val > 0 else 99]
                        else:
                            probes = [before_d[field], "__wrong_sentinel__"]
                        for alt in probes:
                            if alt == new_val:
                                continue
                            mutated = replace(next_state, **{field: alt})
                            all_ok = not _check_invariants(mutated) and all(
                                c(state, mutated, param) is True for c in post_clauses
                            )
                            if all_ok:
                                pinned_failures[name] = (
                                    f"field {field!r} not pinned: mutated to {alt!r} still satisfied all postconditions & invariants"
                                )
                                break

                nk = _state_key(next_state)
                graph[sk].add(nk)
                if nk not in visited:
                    visited[nk] = next_state
                    graph[nk] = set()
                    queue.append(nk)

    missing_vals = [k for k, v in numeric_seen.items() if not v]
    if missing_vals:
        failures.append(f"FAIL  values:advance_progress  missing probes: {', '.join(missing_vals)}")
    else:
        lines.append("PASS  values:advance_progress  covers zero, negative, fraction, and past-limit probes")

    for action in actions:
        name = action["name"]
        if name in guard_failures:
            failures.append(f"FAIL  guard:{name}  {guard_failures[name]}")
        else:
            lines.append(f"PASS  guard:{name}  refuses=throw agreed across all explored states")

        if name in frame_failures:
            failures.append(f"FAIL  frame:{name}  {frame_failures[name]}")
        else:
            lines.append(f"PASS  frame:{name}  all untouched fields preserved")

        if name in post_failures:
            failures.append(f"FAIL  post:{name}  {post_failures[name]}")
        else:
            lines.append(f"PASS  post:{name}  all clauses held")

        if name in pinned_failures:
            failures.append(f"FAIL  pinned:{name}  {pinned_failures[name]}")
        else:
            lines.append(f"PASS  pinned:{name}  every changed field pinned (sampled)")

        if action_hits[name] == 0:
            failures.append(f"FAIL  reachable:{name}  step was never enabled in any reachable state")

    if inv_failures:
        for err in inv_failures:
            failures.append(f"FAIL  invariant  {err}")
    else:
        lines.append(f"PASS  invariants  all 7 invariants held across {len(visited)} reachable states")

    if bounded:
        failures.append("FAIL  liveness  search was BOUNDED; liveness undecided")
    else:
        rev: dict[str, set[str]] = {k: set() for k in visited}
        for u, nbrs in graph.items():
            for v in nbrs:
                rev[v].add(u)

        def can_reach(target_pred: Callable[[WorkflowState], bool]) -> set[str]:
            good = {k for k, st in visited.items() if target_pred(st)}
            q = deque(good)
            while q:
                cur = q.popleft()
                for prev in rev[cur]:
                    if prev not in good:
                        good.add(prev)
                        q.append(prev)
            return good

        reaches_auth_settled = can_reach(lambda st: st.auth in ("connected", "error"))
        connecting_keys = {k for k, st in visited.items() if st.auth == "connecting"}
        stuck_connecting = connecting_keys - reaches_auth_settled
        if stuck_connecting:
            failures.append(f"FAIL  liveness:connecting-terminates  {len(stuck_connecting)} connecting states cannot settle")
        else:
            lines.append(
                f"PASS  liveness:connecting-terminates  all {len(connecting_keys)} connecting states reach connected/error (strong fairness + bounded OAuth timeout)"
            )

        reaches_settled = can_reach(lambda st: st.job_status in ("done", "error", "cancelled"))
        uploading_keys = {k for k, st in visited.items() if st.job_status == "uploading"}
        stuck_uploading = uploading_keys - reaches_settled
        if stuck_uploading:
            failures.append(f"FAIL  liveness:uploading-terminates  {len(stuck_uploading)} uploading states cannot settle")
        else:
            lines.append(
                f"PASS  liveness:uploading-terminates  all {len(uploading_keys)} uploading states reach done/error/cancelled (strong fairness)"
            )

        reaches_done = can_reach(lambda st: st.job_status == "done")
        ready_keys = {
            k
            for k, st in visited.items()
            if st.auth == "connected" and bool(st.selected_pdf) and st.active_job_id < MAX_JOB_ID_MODEL
        }
        stuck_ready = ready_keys - reaches_done
        if stuck_ready:
            failures.append(f"FAIL  liveness:ready-reaches-done  {len(stuck_ready)} ready states cannot reach done")
        else:
            lines.append(
                f"PASS  liveness:ready-reaches-done  all {len(ready_keys)} connected+PDF states reach done (strong fairness)"
            )

    summary = {
        "level": "bounded" if bounded else "exhaustive",
        "states": len(visited),
        "transitions_checked": transitions_checked,
        "actions": len(actions),
        "assumptions": [
            f"bounded model: MAX_HISTORY={MAX_HISTORY_MODEL}, MAX_JOB_ID={MAX_JOB_ID_MODEL}, progress lattice {{0, 50, 100}} plus boundary probes",
            "single workflow instance serialized by AppBridge lock; OAuth bounded by OAUTH_TIMEOUT_SECONDS",
            "strong fairness: every continuously enabled completion/cancel/fail transition is eventually taken",
        ],
    }
    return len(failures) == 0, lines + failures, summary


def verify_filename_and_qr_properties() -> tuple[bool, list[str]]:
    """Verify NFC/NFD collision-free filenames, link safety, and QR PNG/SVG invariants."""
    lines: list[str] = []
    failures: list[str] = []

    # 1. Collision-free (Unicode NFC/NFD + case-insensitive) + traversal-safe filenames
    nfd_kyiv = unicodedata.normalize("NFD", "QR_Київ.png")
    nfc_kyiv = unicodedata.normalize("NFC", "Київ")
    adversarial_stems = [
        "Report",
        "report",
        "REPORT",
        nfc_kyiv,
        "../../etc/passwd",
        "Меню Весна 2026: фінал?",
        "a" * 160,
        "...",
        "",
        "file\x00name",
        "slash/and\\back",
    ]
    existing_sets: list[list[str]] = [
        [],
        ["QR_Report.png", "qr_report_2.PNG"],
        [nfd_kyiv],
        ["QR_document.png", "QR_document_2.png"],
        ["QR_Меню Весна 2026_ фінал.png"],
    ]
    checked_names = 0
    for existing in existing_sets:
        taken_norm = {unicodedata.normalize("NFC", e).casefold() for e in existing}
        for stem in adversarial_stems:
            for ext in ("png", "svg"):
                checked_names += 1
                out = make_unique_output_name("QR", stem, ext, existing)
                if unicodedata.normalize("NFC", out).casefold() in taken_norm:
                    failures.append(f"FAIL  property:collision-free-filename  returned colliding {out!r} for {stem!r}")
                if "/" in out or "\\" in out or ".." in out or "\x00" in out:
                    failures.append(f"FAIL  property:path-safe-filename  unsafe characters in {out!r}")
                if not out.endswith("." + ext):
                    failures.append(f"FAIL  property:extension-preserved  bad ext in {out!r}")
    if not failures:
        lines.append(
            f"PASS  property:filename-safety  {checked_names} adversarial cases collision-free (NFC/NFD + case-insensitive) and path-safe (sampled)"
        )

    # 2. Link normalization safety property
    for bad in ("", "   ", "javascript:alert(1)", "vbscript:x", "data:text/html,x", "file:///etc/passwd", "http://a\nb"):
        try:
            normalize_link(bad)
            failures.append(f"FAIL  property:link-safety  accepted unsafe/empty link {bad!r}")
        except Exception:
            pass
    if normalize_link("example.com/menu") != "https://example.com/menu":
        failures.append("FAIL  property:link-normalization  bare domain did not normalize to https://")
    elif normalize_link("user@example.com") != "user@example.com":
        failures.append("FAIL  property:link-normalization  bare email misclassified as URL")
    else:
        lines.append("PASS  property:link-normalization  bare domains normalized, emails preserved, unsafe schemes rejected (sampled)")

    # 3. QR PNG + SVG contrast, quiet-zone, and strict XML parsing property
    ink_ratio = contrast_ratio(QR_INK_HEX, QR_BG_HEX)
    cap_ratio = contrast_ratio(QR_CAPTION_HEX, QR_BG_HEX)
    if ink_ratio < 12.0 or cap_ratio < 12.0:
        failures.append(f"FAIL  property:qr-contrast  contrast too low (ink={ink_ratio:.2f}, cap={cap_ratio:.2f})")
    else:
        png_low_rejected = False
        svg_low_rejected = False
        try:
            generate_qr_png_bytes("https://example.com", QRRenderOptions(ink_color="#999999", bg_color="#FFFFFF"))
        except ValueError:
            png_low_rejected = True
        try:
            generate_qr_svg("https://example.com", QRRenderOptions(ink_color="#999999", bg_color="#FFFFFF"))
        except ValueError:
            svg_low_rejected = True

        if not (png_low_rejected and svg_low_rejected):
            failures.append("FAIL  property:qr-contrast  low-contrast #999999 on #FFFFFF was not refused in PNG and SVG")
        else:
            # Verify strict XML 1.0 parse with control chars + XML special chars
            svg = generate_qr_svg(
                "https://example.com?a=1&b=2",
                QRRenderOptions(caption="Menu\x01\x0b2026 & <script>x</script>"),
            )
            try:
                ET.fromstring(svg)
            except ET.ParseError as exc:
                failures.append(f"FAIL  property:svg-xml-valid  generated malformed SVG XML: {exc}")
            else:
                # Verify bottom quiet zone (all 4*box_size rows below QR modules are pure bg)
                opts = QRRenderOptions(caption="Test Caption", box_size=10, border=4)
                img, modules = generate_qr_image("https://example.com", opts)
                qr_end = (modules + opts.border * 2) * opts.box_size
                quiet_start = (modules + opts.border) * opts.box_size
                quiet_clean = all(
                    img.getpixel((x, y)) == (255, 255, 255)
                    for y in range(quiet_start, qr_end)
                    for x in range(0, img.width, 10)
                )
                if not quiet_clean:
                    failures.append("FAIL  property:qr-quiet-zone  caption encroached into 4-module bottom quiet zone")
                else:
                    lines.append(
                        f"PASS  property:qr-contrast-quietzone-svg  ink={ink_ratio:.1f}:1, caption={cap_ratio:.1f}:1, quiet zone intact, SVG XML 1.0 valid"
                    )

    return len(failures) == 0, lines + failures


def main() -> int:
    wf_ok, wf_lines, summary = verify_workflow_model()
    aux_ok, aux_lines = verify_filename_and_qr_properties()

    print(f"PDF Drive QR Formal Verification ({summary['level']})")
    print(
        f"Explored {summary['states']} reachable states, {summary['transitions_checked']} state-action probes across {summary['actions']} actions."
    )
    for assumption in summary["assumptions"]:
        print(f"  assumption: {assumption}")
    print("-" * 72)
    for line in wf_lines + aux_lines:
        print(line)

    if wf_ok and aux_ok:
        print("-" * 72)
        print("ALL PROPERTIES HOLD")
        return 0
    print("-" * 72)
    print("VERIFICATION FAILED")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
