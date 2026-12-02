(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  const state = {
    folderId: null,
    search: "",
    sort: "name",
    order: "asc",
    page: 1,
    mode: "folders", // "folders" | "series"
  };

  let ffmpegAvailable = false;

  const appHeader = el("appHeader");
  const libraryView = el("libraryView");
  const searchInput = el("searchInput");
  const sortSelect = el("sortSelect");
  const sortOrderBtn = el("sortOrderBtn");
  const tabFolders = el("tabFolders");
  const tabSeries = el("tabSeries");
  const breadcrumbs = el("breadcrumbs");
  const foldersSection = el("foldersSection");
  const foldersGrid = el("foldersGrid");
  const videosSection = el("videosSection");
  const videosGrid = el("videosGrid");
  const seriesSection = el("seriesSection");
  const seriesList = el("seriesList");
  const emptyState = el("emptyState");
  const emptyMessage = el("emptyMessage");
  const paginationBar = el("paginationBar");
  const prevPageBtn = el("prevPageBtn");
  const nextPageBtn = el("nextPageBtn");
  const pageInfo = el("pageInfo");
  const continueSection = el("continueSection");
  const continueGrid = el("continueGrid");
  const viewerNotice = el("viewerNotice");

  const settingsToggleBtn = el("settingsToggleBtn");
  const settingsPanel = el("settingsPanel");
  const resumeEnabledChk = el("resumeEnabledChk");
  const autoplayNextChk = el("autoplayNextChk");
  const clearHistoryBtn = el("clearHistoryBtn");

  const player = new window.LocalFlixPlayerController(
    () => {
      appHeader.classList.remove("hidden");
      libraryView.classList.remove("hidden");
      history.replaceState(null, "", "/");
      renderContinueWatching();
      loadLibrary();
    },
    (id) => openPlayer(id)
  );

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB"];
    const idx = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
    return `${(bytes / Math.pow(1024, idx)).toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
  }

  function formatDuration(sec) {
    if (!sec) return "";
    const mins = Math.floor(sec / 60);
    const rem = Math.floor(sec % 60);
    return `${mins}:${String(rem).padStart(2, "0")}`;
  }

  function compatClass(status) {
    if (status === "plays_natively" || status === "likely_native") return "compat-ok";
    if (status === "needs_conversion") return "compat-bad";
    return "compat-warn";
  }

  function buildMediaCard(item, progressRecord) {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "media-card";
    card.setAttribute("aria-label", `Play ${item.name}`);

    const thumbWrap = document.createElement("div");
    thumbWrap.className = "thumb-wrap";

    const placeholder = document.createElement("div");
    placeholder.className = "thumb-placeholder";
    placeholder.innerHTML =
      '<svg viewBox="0 0 24 24" width="32" height="32" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">' +
      '<polygon points="7 4 19 12 7 20 7 4"/></svg>';
    thumbWrap.appendChild(placeholder);

    if (ffmpegAvailable) {
      const img = document.createElement("img");
      img.loading = "lazy";
      img.alt = "";
      img.src = `/api/media/${encodeURIComponent(item.id)}/thumbnail`;
      img.addEventListener("error", () => {
        img.classList.add("hidden");
      });
      thumbWrap.appendChild(img);
    }

    const extPill = document.createElement("span");
    extPill.className = "ext-pill";
    extPill.textContent = item.ext.replace(".", "").toUpperCase();
    thumbWrap.appendChild(extPill);

    const prog = progressRecord || window.LocalFlixStorage.getProgress(item);
    if (prog && prog.watched) {
      const wp = document.createElement("span");
      wp.className = "watched-pill";
      wp.textContent = "Watched";
      thumbWrap.appendChild(wp);
    } else if (prog && prog.duration > 0 && prog.position > 5) {
      const strip = document.createElement("div");
      strip.className = "progress-strip";
      const fill = document.createElement("div");
      fill.className = "progress-fill";
      fill.style.width = `${Math.min(100, Math.round((prog.position / prog.duration) * 100))}%`;
      strip.appendChild(fill);
      thumbWrap.appendChild(strip);
    }

    const body = document.createElement("div");
    body.className = "card-body";

    const title = document.createElement("div");
    title.className = "card-title";
    title.textContent = item.name;
    body.appendChild(title);

    const meta = document.createElement("div");
    meta.className = "card-meta";
    const dur = item.duration ? ` · ${formatDuration(item.duration)}` : "";
    const dateStr = item.modified_iso ? item.modified_iso.slice(0, 10) : "";
    meta.textContent = `${formatBytes(item.size)}${dur}${dateStr ? ` · ${dateStr}` : ""}`;
    body.appendChild(meta);

    if (item.compatibility) {
      const badge = document.createElement("span");
      badge.className = `compat-badge ${compatClass(item.compatibility.status)}`;
      badge.textContent = item.compatibility.label;
      badge.title = item.compatibility.reason;
      body.appendChild(badge);
    }

    card.appendChild(thumbWrap);
    card.appendChild(body);
    card.addEventListener("click", () => openPlayer(item.id));
    return card;
  }

  function renderContinueWatching() {
    const prefs = window.LocalFlixStorage.getPrefs();
    if (!prefs.resumeEnabled) {
      continueSection.classList.add("hidden");
      return;
    }
    const all = Object.values(window.LocalFlixStorage.getAllProgress() || {})
      .filter((p) => p && !p.watched && p.position > 5 && p.duration > 0)
      .sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0))
      .slice(0, 10);

    if (all.length === 0) {
      continueSection.classList.add("hidden");
      return;
    }
    continueGrid.innerHTML = "";
    for (const p of all) {
      continueGrid.appendChild(buildMediaCard(p, p));
    }
    continueSection.classList.remove("hidden");
  }

  async function loadLibrary() {
    const params = new URLSearchParams({
      search: state.search,
      sort: state.sort,
      order: state.order,
      page: String(state.page),
      page_size: "48",
    });
    if (state.folderId) params.set("folder_id", state.folderId);

    const resp = await fetch(`/api/library?${params.toString()}`);
    if (resp.status === 401) {
      viewerNotice.textContent = "Session expired. Scan the host QR code again.";
      viewerNotice.classList.remove("hidden");
      return;
    }
    const libData = await resp.json();
    ffmpegAvailable = Boolean(libData.ffmpeg_available);

    // Breadcrumbs
    breadcrumbs.innerHTML = "";
    for (let i = 0; i < (libData.breadcrumbs || []).length; i += 1) {
      const c = libData.breadcrumbs[i];
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `crumb-btn ${i === libData.breadcrumbs.length - 1 ? "current" : ""}`;
      btn.textContent = c.name || "Root";
      btn.addEventListener("click", () => {
        state.folderId = c.id;
        state.search = "";
        searchInput.value = "";
        state.page = 1;
        loadLibrary();
      });
      breadcrumbs.appendChild(btn);
    }

    // Folders
    foldersGrid.innerHTML = "";
    const folders = libData.folders || [];
    foldersSection.classList.toggle("hidden", folders.length === 0);
    for (const f of folders) {
      const fBtn = document.createElement("button");
      fBtn.type = "button";
      fBtn.className = "folder-card";
      const nameEl = document.createElement("strong");
      nameEl.textContent = f.name;
      const countEl = document.createElement("span");
      countEl.className = "card-meta";
      countEl.textContent = `${f.video_count} video${f.video_count === 1 ? "" : "s"}`;
      fBtn.appendChild(nameEl);
      fBtn.appendChild(countEl);
      fBtn.addEventListener("click", () => {
        state.folderId = f.id;
        state.page = 1;
        loadLibrary();
      });
      foldersGrid.appendChild(fBtn);
    }

    // Videos
    videosGrid.innerHTML = "";
    const items = libData.items || [];
    for (const item of items) {
      videosGrid.appendChild(buildMediaCard(item));
    }

    const noContent = items.length === 0 && folders.length === 0;
    emptyState.classList.toggle("hidden", !noContent);
    emptyMessage.textContent = state.search
      ? window.LocalFlixI18n.t("emptySearch")
      : window.LocalFlixI18n.t("emptyFolder");

    const totalPages = libData.total_pages || 1;
    paginationBar.classList.toggle("hidden", totalPages <= 1);
    pageInfo.textContent = `Page ${libData.page} of ${totalPages}`;
    prevPageBtn.disabled = libData.page <= 1;
    nextPageBtn.disabled = libData.page >= totalPages;
  }

  async function loadSeries() {
    const resp = await fetch("/api/series");
    if (!resp.ok) return;
    const data = await resp.json();
    ffmpegAvailable = Boolean(data.ffmpeg_available);
    seriesList.innerHTML = "";
    const groups = data.series || [];
    if (groups.length === 0) {
      const p = document.createElement("p");
      p.className = "card-meta";
      p.textContent = "No multi-episode folders or series detected yet.";
      seriesList.appendChild(p);
      return;
    }
    for (const g of groups) {
      const box = document.createElement("div");
      box.className = "series-group";
      const h3 = document.createElement("h3");
      h3.textContent = `${g.series} (${g.episode_count})`;
      box.appendChild(h3);
      const grid = document.createElement("div");
      grid.className = "media-grid";
      for (const ep of g.episodes) {
        grid.appendChild(buildMediaCard(ep));
      }
      box.appendChild(grid);
      seriesList.appendChild(box);
    }
  }

  function openPlayer(itemId) {
    appHeader.classList.add("hidden");
    settingsPanel.classList.add("hidden");
    libraryView.classList.add("hidden");
    history.replaceState(null, "", `/watch?id=${encodeURIComponent(itemId)}`);
    player.open(itemId);
  }

  function setMode(mode) {
    state.mode = mode;
    const isSeries = mode === "series";
    tabFolders.classList.toggle("active", !isSeries);
    tabSeries.classList.toggle("active", isSeries);
    tabFolders.setAttribute("aria-selected", String(!isSeries));
    tabSeries.setAttribute("aria-selected", String(isSeries));
    foldersSection.classList.toggle("hidden", isSeries || foldersGrid.children.length === 0);
    videosSection.classList.toggle("hidden", isSeries);
    breadcrumbs.classList.toggle("hidden", isSeries);
    seriesSection.classList.toggle("hidden", !isSeries);
    if (isSeries) {
      loadSeries();
    } else {
      loadLibrary();
    }
  }

  // Event wiring
  let searchTimer = null;
  searchInput.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.search = searchInput.value.trim();
      state.page = 1;
      if (state.mode !== "folders") setMode("folders");
      else loadLibrary();
    }, 220);
  });

  sortSelect.addEventListener("change", () => {
    state.sort = sortSelect.value;
    state.page = 1;
    loadLibrary();
  });

  sortOrderBtn.addEventListener("click", () => {
    state.order = state.order === "asc" ? "desc" : "asc";
    sortOrderBtn.textContent = state.order === "asc" ? "Asc" : "Desc";
    state.page = 1;
    loadLibrary();
  });

  tabFolders.addEventListener("click", () => setMode("folders"));
  tabSeries.addEventListener("click", () => setMode("series"));

  prevPageBtn.addEventListener("click", () => {
    if (state.page > 1) {
      state.page -= 1;
      loadLibrary();
    }
  });

  nextPageBtn.addEventListener("click", () => {
    state.page += 1;
    loadLibrary();
  });

  el("homeBrandBtn").addEventListener("click", (evt) => {
    evt.preventDefault();
    if (!el("playerView").classList.contains("hidden")) player.close();
    state.folderId = null;
    state.search = "";
    searchInput.value = "";
    setMode("folders");
  });

  settingsToggleBtn.addEventListener("click", () => {
    const hidden = settingsPanel.classList.toggle("hidden");
    settingsToggleBtn.setAttribute("aria-expanded", String(!hidden));
  });

  const prefs = window.LocalFlixStorage.getPrefs();
  resumeEnabledChk.checked = prefs.resumeEnabled;
  autoplayNextChk.checked = prefs.autoplayNext;

  resumeEnabledChk.addEventListener("change", () => {
    const next = window.LocalFlixStorage.getPrefs();
    next.resumeEnabled = resumeEnabledChk.checked;
    window.LocalFlixStorage.savePrefs(next);
    renderContinueWatching();
  });

  autoplayNextChk.addEventListener("change", () => {
    const next = window.LocalFlixStorage.getPrefs();
    next.autoplayNext = autoplayNextChk.checked;
    window.LocalFlixStorage.savePrefs(next);
  });

  clearHistoryBtn.addEventListener("click", () => {
    window.LocalFlixStorage.clearAllProgress();
    renderContinueWatching();
    loadLibrary();
  });

  // Initial route check
  const urlParams = new URLSearchParams(window.location.search);
  const watchId = urlParams.get("id");
  renderContinueWatching();
  if (window.location.pathname === "/watch" && watchId) {
    openPlayer(watchId);
  } else {
    loadLibrary();
  }
})();
