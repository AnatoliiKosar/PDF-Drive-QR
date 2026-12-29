/* PDF Drive QR — Frontend Controller (pywebview + hardened --web transport) */

(() => {
  "use strict";

  const ROOT_CRUMB = { id: "root", name: "Мій диск" };

  const ui = {
    tab: "pdf",
    snapshot: null,
    lastStateSeq: -1,
    breadcrumbs: [ROOT_CRUMB],
    folders: [],
    foldersLoading: false,
    folderSearch: "",
    historySearch: "",
    dialogOpener: null,
    toastTimer: null,
    pollTimer: null,
    lastAuth: null,
    lastCompletedJobId: 0,
    lastJobStatus: "idle",
    dragDepth: 0,
    eventsBound: false,
    initStarted: false,
  };

  // Explicit positional argument mapping for pywebview native JS bridge
  const NATIVE_ARGS = {
    connect_drive: ["interactive"],
    list_folders: ["parent_id", "search_query"],
    create_folder: ["parent_id", "name"],
    select_folder: ["folder_id", "folder_name"],
    select_pdf_path: ["raw_path"],
    generate_link_qr: ["raw_link", "custom_label"],
    preview_history_item: ["record_id"],
    delete_history_item: ["record_id"],
    copy_link: ["url"],
    open_qr_file: ["path_str"],
    reveal_qr_file: ["path_str"],
    open_drive_url: ["url"],
  };

  function getCsrfToken() {
    const meta = document.querySelector('meta[name="x-csrf-token"]');
    return meta ? meta.getAttribute("content") || "" : "";
  }

  // ── Transport: pywebview native bridge OR hardened localhost HTTP ──────
  function isNativeBridge() {
    return Boolean(window.pywebview && window.pywebview.api);
  }

  async function callApi(method, params = {}) {
    if (isNativeBridge()) {
      const fn = window.pywebview.api[method];
      if (!fn) throw new Error(`API method missing: ${method}`);
      if (method === "update_settings") {
        return await fn(params);
      }
      const order = NATIVE_ARGS[method];
      if (!order) return await fn();
      return await fn(...order.map((key) => params[key]));
    }
    const resp = await fetch(`/api/${method}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": getCsrfToken(),
      },
      body: JSON.stringify(params),
    });
    return await resp.json();
  }

  // ── DOM helpers ────────────────────────────────────────────────────────
  const $ = (id) => document.getElementById(id);

  function showAlert(message) {
    if (!message) {
      $("alert-banner").classList.add("hidden");
      $("alert-message").textContent = "";
      return;
    }
    $("alert-message").textContent = message;
    $("alert-banner").classList.remove("hidden");
  }

  function showToast(message) {
    const el = $("toast");
    el.textContent = message;
    el.classList.remove("hidden");
    clearTimeout(ui.toastTimer);
    ui.toastTimer = setTimeout(() => el.classList.add("hidden"), 2800);
  }

  function openModal(dialogId, openerEl) {
    ui.dialogOpener = openerEl || document.activeElement;
    const dlg = $(dialogId);
    if (!dlg.open) dlg.showModal();
    const target =
      dialogId === "confirm-clear-dialog"
        ? $("btn-cancel-clear-history")
        : dlg.querySelector("input:not([readonly]), button.btn-primary");
    if (target) target.focus();
  }

  function closeModal(dialogId) {
    const dlg = $(dialogId);
    if (dlg.open) dlg.close();
    if (ui.dialogOpener && typeof ui.dialogOpener.focus === "function") {
      ui.dialogOpener.focus();
    }
    ui.dialogOpener = null;
  }

  function clearDragVisual() {
    ui.dragDepth = 0;
    const dz = $("pdf-dropzone");
    if (dz) dz.classList.remove("drag-active");
  }

  // ── Theme ──────────────────────────────────────────────────────────────
  function applyTheme(theme) {
    const resolved =
      theme === "dark" ||
      (theme === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches)
        ? "dark"
        : "light";
    document.documentElement.setAttribute("data-theme", resolved);
    $("icon-moon").classList.toggle("hidden", resolved === "dark");
    $("icon-sun").classList.toggle("hidden", resolved !== "dark");
  }

  // ── Tabs ───────────────────────────────────────────────────────────────
  const TAB_ORDER = ["pdf", "link", "history"];

  function switchTab(tabName) {
    ui.tab = tabName;
    document.querySelectorAll(".seg-tab").forEach((btn) => {
      const active = btn.dataset.tab === tabName;
      btn.setAttribute("aria-selected", active ? "true" : "false");
      btn.setAttribute("tabindex", active ? "0" : "-1");
    });
    TAB_ORDER.forEach((name) => {
      $(`panel-${name}`).classList.toggle("hidden", name !== tabName);
    });
    if (tabName === "link") {
      $("link-input").focus();
    }
  }

  // ── Render State (strictly monotonic by state_seq) ─────────────────────
  function renderSnapshot(snap) {
    if (!snap) return;
    if (typeof snap.state_seq === "number" && snap.state_seq < ui.lastStateSeq) {
      return; // Discard out-of-order stale snapshot
    }
    if (typeof snap.state_seq === "number") {
      ui.lastStateSeq = snap.state_seq;
    }

    clearDragVisual();
    const prevAuth = ui.lastAuth;
    const prevJobStatus = ui.lastJobStatus;
    ui.snapshot = snap;
    const {
      state,
      settings,
      history,
      pdf_meta,
      current_preview,
      stage_text,
      demo_mode,
      credentials_available,
      data_dir,
    } = snap;
    ui.lastAuth = state.auth;
    ui.lastJobStatus = state.job_status;

    if (
      prevJobStatus === "uploading" &&
      state.job_status === "done" &&
      state.active_job_id > ui.lastCompletedJobId
    ) {
      ui.lastCompletedJobId = state.active_job_id;
      showToast("PDF завантажено на Drive, QR-код збережено");
    } else if (prevJobStatus === "uploading" && state.job_status === "cancelled") {
      showToast("Завантаження скасовано");
    }

    applyTheme(settings.theme);
    $("demo-badge").classList.toggle("hidden", !demo_mode);
    $("history-count-badge").textContent = String(history.length);

    // Topbar Auth Pill
    const pill = $("auth-status-pill");
    pill.className = `status-pill status-${state.auth}`;
    const authBtn = $("btn-auth");
    const authLabel = $("btn-auth-label");
    const inlineConnectBtn = $("btn-connect-inline");

    if (state.auth === "connected") {
      $("auth-status-text").textContent = state.account_email || "Drive підключено";
      authLabel.textContent = "Вийти";
      authBtn.disabled = state.job_status === "uploading";
      inlineConnectBtn.disabled = false;
    } else if (state.auth === "connecting") {
      $("auth-status-text").textContent = "Підключення…";
      authLabel.textContent = "Очікування…";
      authBtn.disabled = true;
      inlineConnectBtn.disabled = true;
    } else if (state.auth === "error") {
      $("auth-status-text").textContent = "Помилка входу";
      authLabel.textContent = "Повторити";
      authBtn.disabled = false;
      inlineConnectBtn.disabled = false;
    } else {
      $("auth-status-text").textContent = "Drive не підключено";
      authLabel.textContent = "Підключити";
      authBtn.disabled = false;
      inlineConnectBtn.disabled = false;
    }

    // Persistent error from workflow state (stays hidden once dismissed via reset_error)
    if ((state.job_status === "error" || state.auth === "error") && state.error_code) {
      showAlert(state.error_code);
    }

    // PDF Dropzone vs Selected File Card
    const hasPdf = Boolean(state.selected_pdf && pdf_meta);
    $("pdf-dropzone").classList.toggle("hidden", hasPdf);
    $("pdf-selected-card").classList.toggle("hidden", !hasPdf);
    if (hasPdf) {
      $("pdf-file-name").textContent = pdf_meta.name;
      $("pdf-file-name").title = pdf_meta.path;
      const parts = [pdf_meta.size_label];
      if (pdf_meta.pages) parts.push(`${pdf_meta.pages} стор.`);
      $("pdf-file-meta").textContent = parts.join(" · ");
    }

    // Drive Explorer visibility
    const connected = state.auth === "connected";
    const uploading = state.job_status === "uploading";
    $("drive-disconnected-state").classList.toggle("hidden", connected);
    $("drive-explorer").classList.toggle("hidden", !connected);
    $("btn-new-folder").disabled = !connected || uploading;
    $("btn-refresh-folders").disabled = !connected || uploading;
    $("selected-folder-pill").textContent = state.selected_folder_name || "Мій диск";
    $("selected-folder-pill").title = state.selected_folder_name || "Мій диск";

    if (!connected) {
      $("drive-disconnected-hint").textContent = credentials_available
        ? "Увійдіть у Google-акаунт, щоб переглядати папки та завантажувати PDF."
        : "Файл credentials.json не знайдено. Покладіть його поруч із програмою та натисніть «Підключити».";
    }

    if (connected && prevAuth !== "connected") {
      ui.breadcrumbs = [ROOT_CRUMB];
      loadFolders("root", "");
    }

    // Output directory
    $("output-dir-label").textContent = settings.output_dir;
    $("output-dir-label").title = settings.output_dir;
    $("settings-output-dir").value = settings.output_dir;
    $("settings-output-dir").title = settings.output_dir;
    $("settings-save-svg").checked = Boolean(settings.save_svg_alongside);
    $("settings-show-caption").checked = Boolean(settings.show_caption);
    $("settings-data-dir").textContent = data_dir || "";

    // Upload progress & CTA
    $("upload-progress-box").classList.toggle("hidden", !uploading);
    $("btn-upload-cancel").classList.toggle("hidden", !uploading);
    $("btn-upload-run").disabled = uploading;
    $("btn-change-pdf").disabled = uploading;
    $("btn-clear-pdf").disabled = uploading;

    if (uploading) {
      const pct = Math.max(0, Math.min(100, Number(state.upload_progress || 0)));
      $("upload-stage-text").textContent = stage_text || "Завантаження на Google Drive…";
      $("upload-percent").textContent = `${pct}%`;
      $("upload-progress-fill").style.width = `${pct}%`;
      $("upload-progressbar").setAttribute("aria-valuenow", String(pct));
    }

    // Poll while uploading or connecting in --web mode
    if (!isNativeBridge() && (uploading || state.auth === "connecting")) {
      startPolling();
    } else {
      stopPolling();
    }

    // Live QR Studio Stage
    renderStudio(current_preview, settings);

    // History Tab
    renderHistory(history, current_preview);

    // Keep folder selection highlight & disabled state fresh
    renderFolderList();
  }

  function renderStudio(preview, settings) {
    const empty = !preview;
    $("studio-empty").classList.toggle("hidden", !empty);
    $("studio-ready").classList.toggle("hidden", empty);
    if (empty) return;

    const kindBadge = $("preview-kind-badge");
    kindBadge.textContent = preview.kind === "pdf" ? "Google Drive PDF" : "Посилання";
    kindBadge.className = preview.kind === "pdf" ? "badge badge-accent" : "badge badge-neutral";

    $("preview-title").textContent = preview.title;
    $("preview-title").title = preview.title;

    const metaParts = [];
    if (preview.folder_name) metaParts.push(preview.folder_name);
    if (preview.file_size) metaParts.push(preview.file_size);
    if (preview.width && preview.height) metaParts.push(`${preview.width}×${preview.height} px`);
    if (preview.created_at) metaParts.push(preview.created_at);
    $("preview-meta").textContent = metaParts.join(" · ");

    $("preview-qr-img").src = preview.data_uri;
    $("preview-url").textContent = preview.url;
    $("preview-url").title = preview.url;

    $("opt-show-caption").checked = Boolean(settings.show_caption);
    document.querySelectorAll(".ec-pill").forEach((btn) => {
      const active = btn.dataset.ec === settings.error_correction;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
  }

  function renderBreadcrumbs() {
    const nav = $("breadcrumbs");
    nav.innerHTML = "";
    const uploading = ui.snapshot?.state?.job_status === "uploading";
    ui.breadcrumbs.forEach((crumb, idx) => {
      if (idx > 0) {
        const sep = document.createElement("span");
        sep.className = "crumb-sep";
        sep.setAttribute("aria-hidden", "true");
        sep.textContent = "/";
        nav.appendChild(sep);
      }
      const btn = document.createElement("button");
      btn.type = "button";
      const isLast = idx === ui.breadcrumbs.length - 1;
      btn.className = isLast ? "crumb-btn crumb-current" : "crumb-btn";
      btn.textContent = crumb.name;
      btn.disabled = uploading;
      btn.addEventListener("click", () => {
        ui.breadcrumbs = ui.breadcrumbs.slice(0, idx + 1);
        ui.folderSearch = "";
        $("folder-search").value = "";
        selectDriveFolder(crumb.id, crumb.name);
        loadFolders(crumb.id, "");
      });
      nav.appendChild(btn);
    });
  }

  function renderFolderList() {
    renderBreadcrumbs();
    const list = $("folder-list");
    list.innerHTML = "";
    const selectedId = ui.snapshot?.state?.selected_folder_id || "root";
    const uploading = ui.snapshot?.state?.job_status === "uploading";

    if (ui.foldersLoading) {
      const msg = document.createElement("div");
      msg.className = "folder-empty-msg";
      msg.textContent = "Завантаження папок…";
      list.appendChild(msg);
      return;
    }

    const currentCrumb = ui.breadcrumbs[ui.breadcrumbs.length - 1];
    if (!ui.folderSearch && currentCrumb.id === "root") {
      const rootRow = createFolderRow(
        { id: "root", name: "Корінь «Мій диск»" },
        selectedId === "root",
        false,
        uploading
      );
      list.appendChild(rootRow);
    }

    if (ui.folders.length === 0) {
      const msg = document.createElement("div");
      msg.className = "folder-empty-msg";
      msg.textContent = ui.folderSearch
        ? "За запитом папок не знайдено."
        : "У цій папці немає підпапок. PDF збережеться прямо сюди.";
      list.appendChild(msg);
      return;
    }

    ui.folders.forEach((folder) => {
      list.appendChild(createFolderRow(folder, selectedId === folder.id, true, uploading));
    });
  }

  function createFolderRow(folder, isSelected, canDive, disabled) {
    const row = document.createElement("div");
    row.className = isSelected ? "folder-row selected" : "folder-row";
    row.setAttribute("role", "listitem");

    const selectBtn = document.createElement("button");
    selectBtn.type = "button";
    selectBtn.className = "folder-select-btn";
    selectBtn.disabled = disabled;
    selectBtn.setAttribute("aria-pressed", isSelected ? "true" : "false");
    selectBtn.innerHTML = `
      <svg class="icon" viewBox="0 0 24 24" aria-hidden="true">
        <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>
      </svg>
      <span class="folder-name"></span>
    `;
    selectBtn.querySelector(".folder-name").textContent = folder.name;
    selectBtn.addEventListener("click", () => {
      const displayName = folder.id === "root" ? "Мій диск" : folder.name;
      selectDriveFolder(folder.id, displayName);
    });
    if (canDive) {
      selectBtn.addEventListener("dblclick", () => {
        if (!disabled) diveIntoFolder(folder);
      });
    }
    row.appendChild(selectBtn);

    if (canDive) {
      const openBtn = document.createElement("button");
      openBtn.type = "button";
      openBtn.className = "folder-open-btn";
      openBtn.disabled = disabled;
      openBtn.setAttribute("aria-label", `Відкрити папку ${folder.name}`);
      openBtn.title = "Відкрити підпапки";
      openBtn.innerHTML = `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>`;
      openBtn.addEventListener("click", () => diveIntoFolder(folder));
      row.appendChild(openBtn);
    }

    return row;
  }

  function diveIntoFolder(folder) {
    const wasSearching = Boolean(ui.folderSearch.trim());
    ui.folderSearch = "";
    $("folder-search").value = "";

    const existingIdx = ui.breadcrumbs.findIndex((c) => c.id === folder.id);
    if (existingIdx >= 0) {
      ui.breadcrumbs = ui.breadcrumbs.slice(0, existingIdx + 1);
    } else if (wasSearching) {
      // Global Drive search can return a folder from any depth — reset trail cleanly
      ui.breadcrumbs = [ROOT_CRUMB, { id: folder.id, name: folder.name }];
    } else {
      ui.breadcrumbs.push({ id: folder.id, name: folder.name });
    }
    selectDriveFolder(folder.id, folder.name);
    loadFolders(folder.id, "");
  }

  function renderHistory(history, currentPreview) {
    const list = $("history-list");
    const clearBtn = $("btn-clear-history");
    clearBtn.classList.toggle("hidden", history.length === 0);

    const q = ui.historySearch.trim().toLowerCase();
    const filtered = q
      ? history.filter(
          (item) =>
            (item.title || "").toLowerCase().includes(q) ||
            (item.url || "").toLowerCase().includes(q) ||
            (item.folder_name || "").toLowerCase().includes(q)
        )
      : history;

    list.innerHTML = "";
    if (filtered.length === 0) {
      const empty = document.createElement("div");
      empty.className = "empty-inline";
      empty.innerHTML = `
        <svg class="empty-inline-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15.5 14"/></svg>
        <p class="empty-inline-title">${q ? "Нічого не знайдено" : "Історія поки порожня"}</p>
        <p class="empty-inline-desc">${
          q
            ? "Спробуйте інший пошуковий запит."
            : "Створені QR-коди зберігаються тут автоматично й залишаються після перезапуску."
        }</p>
      `;
      list.appendChild(empty);
      return;
    }

    filtered.forEach((item) => {
      const row = document.createElement("div");
      const active = currentPreview && currentPreview.id === item.id;
      row.className = active ? "history-item active" : "history-item";

      const mainBtn = document.createElement("button");
      mainBtn.type = "button";
      mainBtn.className = "history-main-btn";
      mainBtn.innerHTML = `
        <div class="history-top">
          <span class="badge ${item.kind === "pdf" ? "badge-accent" : "badge-neutral"}">${
            item.kind === "pdf" ? "PDF" : "URL"
          }</span>
          <span class="history-title"></span>
        </div>
        <div class="history-sub tabular"></div>
      `;
      mainBtn.querySelector(".history-title").textContent = item.title;
      const meta = [item.folder_name, item.created_at].filter(Boolean).join(" · ");
      mainBtn.querySelector(".history-sub").textContent = meta || item.url;
      mainBtn.addEventListener("click", async () => {
        try {
          const res = await callApi("preview_history_item", { record_id: item.id });
          if (res.ok && res.snapshot) renderSnapshot(res.snapshot);
          else if (res.error) showAlert(res.error);
        } catch (err) {
          showAlert(String(err));
        }
      });

      const actions = document.createElement("div");
      actions.className = "history-actions";

      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "btn btn-icon-sm";
      copyBtn.setAttribute("aria-label", `Копіювати посилання для ${item.title}`);
      copyBtn.title = "Копіювати посилання";
      copyBtn.innerHTML = `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`;
      copyBtn.addEventListener("click", async () => {
        try {
          const res = await callApi("copy_link", { url: item.url });
          if (res.ok) showToast("Посилання скопійовано");
          else if (res.error) showAlert(res.error);
        } catch (err) {
          showAlert(String(err));
        }
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn btn-icon-sm";
      delBtn.setAttribute("aria-label", `Видалити ${item.title} з історії`);
      delBtn.title = "Видалити з історії";
      delBtn.innerHTML = `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>`;
      delBtn.addEventListener("click", async () => {
        try {
          const res = await callApi("delete_history_item", { record_id: item.id });
          if (res.ok && res.snapshot) {
            renderSnapshot(res.snapshot);
            showToast("Запис видалено з історії");
          }
        } catch (err) {
          showAlert(String(err));
        }
      });

      actions.appendChild(copyBtn);
      actions.appendChild(delBtn);
      row.appendChild(mainBtn);
      row.appendChild(actions);
      list.appendChild(row);
    });
  }

  // ── Actions ────────────────────────────────────────────────────────────
  let folderReqSeq = 0;
  async function loadFolders(parentId, searchQuery) {
    const seq = ++folderReqSeq;
    ui.foldersLoading = true;
    renderFolderList();
    try {
      const res = await callApi("list_folders", {
        parent_id: parentId || "root",
        search_query: searchQuery || "",
      });
      if (seq !== folderReqSeq) return;
      if (!res.ok) {
        ui.folders = [];
        showAlert(res.error || "Не вдалося завантажити папки Google Drive.");
      } else {
        ui.folders = res.folders || [];
      }
    } catch (err) {
      if (seq !== folderReqSeq) return;
      ui.folders = [];
      showAlert(`Помилка завантаження папок: ${err}`);
    } finally {
      if (seq === folderReqSeq) {
        ui.foldersLoading = false;
        renderFolderList();
      }
    }
  }

  async function selectDriveFolder(folderId, folderName) {
    try {
      const res = await callApi("select_folder", {
        folder_id: folderId,
        folder_name: folderName,
      });
      if (res.ok && res.snapshot) renderSnapshot(res.snapshot);
      else if (res.error) showAlert(res.error);
    } catch (err) {
      showAlert(String(err));
    }
  }

  async function handleAuthClick() {
    showAlert("");
    try {
      const auth = ui.snapshot?.state?.auth;
      if (auth === "connected") {
        folderReqSeq += 1; // Invalidate any in-flight folder request before disconnect
        const res = await callApi("disconnect_drive");
        if (res.ok && res.snapshot) {
          ui.folders = [];
          ui.foldersLoading = false;
          ui.breadcrumbs = [ROOT_CRUMB];
          renderSnapshot(res.snapshot);
          showToast("Вийшли з Google Drive");
        } else if (res.error) {
          showAlert(res.error);
        }
        return;
      }
      const res = await callApi("connect_drive", { interactive: true });
      if (res.ok && res.snapshot) renderSnapshot(res.snapshot);
      else if (res.error) showAlert(res.error);
    } catch (err) {
      showAlert(String(err));
    }
  }

  async function handlePickPdf() {
    showAlert("");
    try {
      const res = await callApi("pick_pdf");
      if (!res.ok && res.error) showAlert(res.error);
      else if (res.snapshot) renderSnapshot(res.snapshot);
    } catch (err) {
      showAlert(String(err));
    }
  }

  async function handleUploadRun() {
    showAlert("");
    try {
      const res = await callApi("start_pdf_upload");
      if (!res.ok) {
        showAlert(res.error || "Не вдалося почати завантаження.");
        return;
      }
      if (res.snapshot) renderSnapshot(res.snapshot);
    } catch (err) {
      showAlert(String(err));
    }
  }

  async function handleLinkSubmit(ev) {
    ev.preventDefault();
    showAlert("");
    const submitBtn = $("btn-link-submit");
    if (submitBtn.disabled) return;

    const input = $("link-input");
    const errEl = $("link-error");
    const raw = input.value.trim();
    const caption = $("link-caption").value.trim();

    errEl.classList.add("hidden");
    input.removeAttribute("aria-invalid");
    submitBtn.disabled = true;

    try {
      const res = await callApi("generate_link_qr", {
        raw_link: raw,
        custom_label: caption,
      });
      if (!res.ok) {
        errEl.textContent = res.error || "Перевірте посилання.";
        errEl.classList.remove("hidden");
        input.setAttribute("aria-invalid", "true");
        input.focus();
        return;
      }
      if (res.snapshot) renderSnapshot(res.snapshot);
      showToast("QR-код створено та збережено");
    } catch (err) {
      showAlert(String(err));
    } finally {
      submitBtn.disabled = false;
    }
  }

  async function handleCreateFolderSubmit(ev) {
    ev.preventDefault();
    const submitBtn = $("btn-create-folder-submit");
    if (submitBtn.disabled) return;

    const input = $("new-folder-name");
    const errEl = $("new-folder-error");
    const name = input.value.trim();
    const parent = ui.breadcrumbs[ui.breadcrumbs.length - 1] || ROOT_CRUMB;

    errEl.classList.add("hidden");
    input.removeAttribute("aria-invalid");
    submitBtn.disabled = true;

    try {
      const res = await callApi("create_folder", {
        parent_id: parent.id,
        name,
      });
      if (!res.ok) {
        errEl.textContent = res.error || "Не вдалося створити папку.";
        errEl.classList.remove("hidden");
        input.setAttribute("aria-invalid", "true");
        input.focus();
        return;
      }
      input.value = "";
      closeModal("folder-dialog");
      if (res.folder) {
        await selectDriveFolder(res.folder.id, res.folder.name);
        await loadFolders(parent.id, "");
        showToast(`Папку «${res.folder.name}» створено`);
      }
    } catch (err) {
      showAlert(String(err));
    } finally {
      submitBtn.disabled = false;
    }
  }

  function startPolling() {
    if (ui.pollTimer) return;
    ui.pollTimer = setInterval(async () => {
      try {
        const resp = await fetch("/api/state", {
          headers: { "X-CSRF-Token": getCsrfToken() },
        });
        if (!resp.ok) return;
        const snap = await resp.json();
        renderSnapshot(snap);
      } catch (_) {}
    }, 180);
  }

  function stopPolling() {
    if (!ui.pollTimer) return;
    clearInterval(ui.pollTimer);
    ui.pollTimer = null;
  }

  // ── Event Binding (strictly once) ──────────────────────────────────────
  function bindEvents() {
    if (ui.eventsBound) return;
    ui.eventsBound = true;

    // Tabs + WAI-ARIA Left/Right arrow navigation
    const tabs = Array.from(document.querySelectorAll(".seg-tab"));
    tabs.forEach((btn, idx) => {
      btn.setAttribute("tabindex", idx === 0 ? "0" : "-1");
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
      btn.addEventListener("keydown", (e) => {
        if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
          e.preventDefault();
          const delta = e.key === "ArrowRight" ? 1 : -1;
          const nextIdx = (idx + delta + tabs.length) % tabs.length;
          tabs[nextIdx].focus();
          switchTab(tabs[nextIdx].dataset.tab);
        }
      });
    });

    // Topbar actions
    $("btn-auth").addEventListener("click", handleAuthClick);
    $("btn-connect-inline").addEventListener("click", handleAuthClick);
    $("btn-dismiss-alert").addEventListener("click", async () => {
      showAlert("");
      const st = ui.snapshot?.state;
      if (st && (st.auth === "error" || st.job_status === "error")) {
        try {
          const res = await callApi("dismiss_error");
          if (res.ok && res.snapshot) renderSnapshot(res.snapshot);
        } catch (_) {}
      }
    });

    $("btn-theme").addEventListener("click", async () => {
      const current = document.documentElement.getAttribute("data-theme") || "light";
      const next = current === "dark" ? "light" : "dark";
      applyTheme(next);
      try {
        const res = await callApi("update_settings", { theme: next });
        if (res.ok && res.snapshot) renderSnapshot(res.snapshot);
      } catch (err) {
        showAlert(String(err));
      }
    });

    $("btn-settings").addEventListener("click", (e) =>
      openModal("settings-dialog", e.currentTarget)
    );

    // PDF Dropzone & selection
    const dropzone = $("pdf-dropzone");
    dropzone.addEventListener("click", handlePickPdf);
    dropzone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        handlePickPdf();
      }
    });

    window.addEventListener("dragenter", (e) => {
      e.preventDefault();
      ui.dragDepth += 1;
      if (ui.tab === "pdf") dropzone.classList.add("drag-active");
    });
    window.addEventListener("dragover", (e) => {
      e.preventDefault();
      if (ui.tab === "pdf") dropzone.classList.add("drag-active");
    });
    window.addEventListener("dragleave", (e) => {
      e.preventDefault();
      ui.dragDepth = Math.max(0, ui.dragDepth - 1);
      if (ui.dragDepth === 0) dropzone.classList.remove("drag-active");
    });
    window.addEventListener("drop", (e) => {
      e.preventDefault();
      clearDragVisual();
      if (!isNativeBridge()) {
        showAlert(
          "Drag & Drop із повним шляхом файлу працює у нативному вікні додатка (запуск без --web)."
        );
      }
    });

    $("btn-change-pdf").addEventListener("click", handlePickPdf);
    $("btn-clear-pdf").addEventListener("click", async () => {
      try {
        const res = await callApi("clear_pdf");
        if (res.ok && res.snapshot) renderSnapshot(res.snapshot);
        else if (res.error) showAlert(res.error);
      } catch (err) {
        showAlert(String(err));
      }
    });

    // Drive explorer controls
    let searchDebounce = null;
    $("folder-search").addEventListener("input", (e) => {
      ui.folderSearch = e.target.value;
      clearTimeout(searchDebounce);
      searchDebounce = setTimeout(() => {
        const current = ui.breadcrumbs[ui.breadcrumbs.length - 1] || ROOT_CRUMB;
        loadFolders(current.id, ui.folderSearch);
      }, 220);
    });

    $("btn-refresh-folders").addEventListener("click", () => {
      const current = ui.breadcrumbs[ui.breadcrumbs.length - 1] || ROOT_CRUMB;
      loadFolders(current.id, ui.folderSearch);
    });

    $("btn-new-folder").addEventListener("click", (e) => {
      const current = ui.breadcrumbs[ui.breadcrumbs.length - 1] || ROOT_CRUMB;
      $("folder-dialog-parent").textContent = `Буде створено всередині: ${current.name}`;
      $("new-folder-error").classList.add("hidden");
      $("new-folder-name").removeAttribute("aria-invalid");
      $("new-folder-name").value = "";
      openModal("folder-dialog", e.currentTarget);
    });
    $("folder-dialog-form").addEventListener("submit", handleCreateFolderSubmit);
    $("new-folder-name").addEventListener("input", () => {
      if ($("new-folder-name").getAttribute("aria-invalid") === "true") {
        $("new-folder-error").classList.add("hidden");
        $("new-folder-name").removeAttribute("aria-invalid");
      }
    });

    // Upload CTA & Cancel
    $("btn-upload-run").addEventListener("click", handleUploadRun);
    $("btn-upload-cancel").addEventListener("click", async () => {
      try {
        const res = await callApi("cancel_active_upload");
        if (res.ok && res.snapshot) renderSnapshot(res.snapshot);
      } catch (err) {
        showAlert(String(err));
      }
    });

    // Output dir picker
    const pickOut = async () => {
      try {
        const res = await callApi("pick_output_dir");
        if (!res.ok && res.error) showAlert(res.error);
        else if (res.snapshot) renderSnapshot(res.snapshot);
      } catch (err) {
        showAlert(String(err));
      }
    };
    $("btn-pick-output").addEventListener("click", pickOut);
    $("btn-settings-pick-dir").addEventListener("click", pickOut);

    // Link form
    $("link-form").addEventListener("submit", handleLinkSubmit);
    $("link-input").addEventListener("input", () => {
      if ($("link-input").getAttribute("aria-invalid") === "true") {
        $("link-error").classList.add("hidden");
        $("link-input").removeAttribute("aria-invalid");
      }
    });

    // History search & clear
    $("history-search").addEventListener("input", (e) => {
      ui.historySearch = e.target.value;
      if (ui.snapshot) renderHistory(ui.snapshot.history, ui.snapshot.current_preview);
    });
    $("btn-clear-history").addEventListener("click", (e) =>
      openModal("confirm-clear-dialog", e.currentTarget)
    );
    $("btn-confirm-clear-history").addEventListener("click", async () => {
      closeModal("confirm-clear-dialog");
      try {
        const res = await callApi("clear_history");
        if (res.ok && res.snapshot) {
          renderSnapshot(res.snapshot);
          showToast("Історію очищено");
        }
      } catch (err) {
        showAlert(String(err));
      }
    });

    // Studio actions
    $("btn-copy-link").addEventListener("click", async () => {
      try {
        const res = await callApi("copy_link", { url: "" });
        if (res.ok) showToast("Посилання скопійовано");
        else if (res.error) showAlert(res.error);
      } catch (err) {
        showAlert(String(err));
      }
    });

    $("btn-open-url-inline").addEventListener("click", async () => {
      try {
        const res = await callApi("open_drive_url", { url: "" });
        if (!res.ok && res.error) showAlert(res.error);
      } catch (err) {
        showAlert(String(err));
      }
    });

    $("btn-open-qr").addEventListener("click", async () => {
      try {
        const res = await callApi("open_qr_file", { path_str: "" });
        if (!res.ok && res.error) showAlert(res.error);
      } catch (err) {
        showAlert(String(err));
      }
    });

    $("btn-copy-qr").addEventListener("click", async () => {
      try {
        const res = await callApi("copy_qr_image");
        if (res.ok) showToast("QR-зображення скопійовано в буфер");
        else if (res.error) showAlert(res.error);
      } catch (err) {
        showAlert(String(err));
      }
    });

    $("btn-save-svg").addEventListener("click", async () => {
      const btn = $("btn-save-svg");
      if (btn.disabled) return;
      btn.disabled = true;
      try {
        const res = await callApi("save_current_svg");
        if (res.ok) {
          if (res.snapshot) renderSnapshot(res.snapshot);
          showToast("Векторний SVG збережено");
        } else if (res.error) {
          showAlert(res.error);
        }
      } catch (err) {
        showAlert(String(err));
      } finally {
        btn.disabled = false;
      }
    });

    $("btn-reveal-qr").addEventListener("click", async () => {
      try {
        const res = await callApi("reveal_qr_file", { path_str: "" });
        if (!res.ok && res.error) showAlert(res.error);
      } catch (err) {
        showAlert(String(err));
      }
    });

    // Live QR studio options & settings toggles
    const toggleCaption = async (checked) => {
      try {
        const res = await callApi("update_settings", { show_caption: checked });
        if (res.ok && res.snapshot) renderSnapshot(res.snapshot);
      } catch (err) {
        showAlert(String(err));
      }
    };
    $("opt-show-caption").addEventListener("change", (e) => toggleCaption(e.target.checked));
    $("settings-show-caption").addEventListener("change", (e) => toggleCaption(e.target.checked));

    $("settings-save-svg").addEventListener("change", async (e) => {
      try {
        const res = await callApi("update_settings", { save_svg_alongside: e.target.checked });
        if (res.ok && res.snapshot) renderSnapshot(res.snapshot);
      } catch (err) {
        showAlert(String(err));
      }
    });

    document.querySelectorAll(".ec-pill").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await callApi("update_settings", { error_correction: btn.dataset.ec });
          if (res.ok && res.snapshot) renderSnapshot(res.snapshot);
        } catch (err) {
          showAlert(String(err));
        }
      });
    });

    // Dialog close buttons, Escape, and backdrop click
    document.querySelectorAll("[data-close-dialog]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.closeDialog));
    });
    document.querySelectorAll("dialog.modal").forEach((dlg) => {
      dlg.addEventListener("cancel", (e) => {
        e.preventDefault();
        closeModal(dlg.id);
      });
      dlg.addEventListener("click", (e) => {
        if (e.target === dlg) closeModal(dlg.id);
      });
    });

    // Global keyboard shortcuts (Cmd/Ctrl, layout-independent via e.code, blocked while modal open)
    window.addEventListener("keydown", (e) => {
      if (document.querySelector("dialog[open]")) return;
      const mod = e.metaKey || e.ctrlKey;
      if (!mod) return;
      if (e.code === "KeyO" || e.key.toLowerCase() === "o") {
        e.preventDefault();
        switchTab("pdf");
        handlePickPdf();
      } else if (e.key === "Enter" && ui.tab === "pdf") {
        e.preventDefault();
        handleUploadRun();
      } else if (e.code === "Digit1" || e.key === "1") {
        e.preventDefault();
        switchTab("pdf");
      } else if (e.code === "Digit2" || e.key === "2") {
        e.preventDefault();
        switchTab("link");
      } else if (e.code === "Digit3" || e.key === "3") {
        e.preventDefault();
        switchTab("history");
      }
    });
  }

  // Push hooks called by Python pywebview backend
  window.__onAppState = (snap) => renderSnapshot(snap);
  window.__onPdfDropped = () => {
    clearDragVisual();
    switchTab("pdf");
  };
  window.__onDropError = (msg) => {
    clearDragVisual();
    showAlert(msg);
  };

  async function init() {
    if (ui.initStarted) return;
    ui.initStarted = true;
    bindEvents();
    try {
      const snap = await callApi("get_bootstrap");
      renderSnapshot(snap);

      // Silent reconnect on startup if a saved token exists
      if (!snap.demo_mode && snap.has_saved_token && snap.state.auth === "disconnected") {
        const res = await callApi("connect_drive", { interactive: false });
        if (res.ok && res.snapshot) renderSnapshot(res.snapshot);
      }
    } catch (err) {
      showAlert(`Не вдалося ініціалізувати інтерфейс: ${err}`);
    }
  }

  // Strictly separate file:// (native pywebview) vs http(s):// (--web preview) bootstrap
  if (window.location.protocol === "file:") {
    if (isNativeBridge()) {
      init();
    } else {
      window.addEventListener("pywebviewready", init, { once: true });
    }
  } else if (document.readyState === "loading") {
    window.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
