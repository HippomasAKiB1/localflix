(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  const sseIndicator = el("sseIndicator");
  const serverStatusBadge = el("serverStatusBadge");
  const alertBanner = el("alertBanner");
  const startBtn = el("startBtn");
  const stopBtn = el("stopBtn");
  const folderInput = el("folderInput");
  const setFolderBtn = el("setFolderBtn");
  const browseBtn = el("browseBtn");
  const rescanBtn = el("rescanBtn");
  const statVideos = el("statVideos");
  const statFolders = el("statFolders");
  const statSize = el("statSize");
  const statViewers = el("statViewers");
  const warningsBox = el("warningsBox");
  const regenTokenBtn = el("regenTokenBtn");
  const qrImage = el("qrImage");
  const qrPlaceholder = el("qrPlaceholder");
  const lanUrlText = el("lanUrlText");
  const copyLanBtn = el("copyLanBtn");
  const localhostUrlText = el("localhostUrlText");
  const previewLink = el("previewLink");
  const mdnsBlock = el("mdnsBlock");
  const mdnsUrlText = el("mdnsUrlText");
  const refreshNetBtn = el("refreshNetBtn");
  const ipSelect = el("ipSelect");
  const firewallBadge = el("firewallBadge");
  const firewallMessage = el("firewallMessage");
  const firewallCmd = el("firewallCmd");
  const allowFirewallBtn = el("allowFirewallBtn");
  const saveSettingsBtn = el("saveSettingsBtn");
  const portInput = el("portInput");
  const mdnsNameInput = el("mdnsNameInput");
  const allowDownloadsChk = el("allowDownloadsChk");
  const enableMdnsChk = el("enableMdnsChk");
  const enableWatcherChk = el("enableWatcherChk");
  const enableTranscodeChk = el("enableTranscodeChk");
  const ffmpegInfo = el("ffmpegInfo");

  let latestStatus = null;
  let lastQrKey = "";

  function showBanner(message, isInfo) {
    if (!message) {
      alertBanner.classList.add("hidden");
      alertBanner.textContent = "";
      return;
    }
    alertBanner.textContent = message;
    alertBanner.classList.remove("hidden");
    alertBanner.classList.toggle("info", Boolean(isInfo));
  }

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB"];
    const i = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
    return `${(bytes / Math.pow(1024, i)).toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
  }

  async function apiPost(url, body) {
    const opts = {
      method: "POST",
      headers: { "Content-Type": "application/json" },
    };
    if (body !== undefined) {
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(url, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `Request failed (${resp.status})`);
    }
    return data;
  }

  function renderStatus(s) {
    latestStatus = s;

    serverStatusBadge.textContent = s.running ? `Running :${s.media_port}` : "Stopped";
    serverStatusBadge.className = `pill ${s.running ? "pill-running" : "pill-stopped"}`;
    startBtn.disabled = s.running;
    stopBtn.disabled = !s.running;

    if (document.activeElement !== folderInput && s.media_root) {
      folderInput.value = s.media_root;
    }

    const stats = s.library_stats || {};
    statVideos.textContent = String(stats.total_videos || 0);
    statFolders.textContent = String(stats.total_folders || 0);
    statSize.textContent = formatBytes(stats.total_size_bytes || 0);
    statViewers.textContent = String(s.approximate_viewers || 0);

    if (stats.warnings && stats.warnings.length > 0) {
      warningsBox.textContent = `Scan warnings: ${stats.warnings.slice(0, 3).join(" | ")}`;
      warningsBox.classList.remove("hidden");
    } else {
      warningsBox.classList.add("hidden");
    }

    // URLs & QR
    if (s.running && s.lan_url_with_token) {
      lanUrlText.textContent = s.lan_url_with_token;
      copyLanBtn.disabled = false;
      const qrKey = s.lan_url_with_token;
      if (qrKey !== lastQrKey) {
        lastQrKey = qrKey;
        qrImage.src = `/api/admin/qr?v=${Date.now()}`;
      }
      qrImage.classList.remove("hidden");
      qrPlaceholder.classList.add("hidden");
    } else {
      lastQrKey = "";
      lanUrlText.textContent = s.running
        ? "No LAN adapter detected (check Wi-Fi)"
        : "Not running";
      copyLanBtn.disabled = true;
      qrImage.classList.add("hidden");
      qrPlaceholder.classList.remove("hidden");
      qrPlaceholder.textContent = s.running
        ? "Connect to Wi-Fi or Ethernet and click Refresh Network."
        : "Start the server to display the phone QR code.";
    }

    if (s.running && s.localhost_viewer_url) {
      localhostUrlText.textContent = `http://127.0.0.1:${s.media_port}`;
      previewLink.href = s.localhost_viewer_url;
      previewLink.classList.remove("disabled");
    } else {
      localhostUrlText.textContent = "Not running";
      previewLink.href = "#";
      previewLink.classList.add("disabled");
    }

    if (s.mdns_url) {
      mdnsUrlText.textContent = s.mdns_url;
      mdnsBlock.classList.remove("hidden");
    } else {
      mdnsBlock.classList.add("hidden");
    }

    // Network candidates
    const preferredIp = (s.settings && s.settings.preferred_ip) || "";
    if (document.activeElement !== ipSelect) {
      ipSelect.innerHTML = "";
      const autoOpt = document.createElement("option");
      autoOpt.value = "";
      autoOpt.textContent = s.selected_ip
        ? `Auto-detect (currently ${s.selected_ip})`
        : "Auto-detect best Wi-Fi / Ethernet";
      ipSelect.appendChild(autoOpt);

      for (const c of s.network_candidates || []) {
        const opt = document.createElement("option");
        opt.value = c.ip;
        opt.textContent = `${c.ip} — ${c.interface_name} [${c.kind}]`;
        ipSelect.appendChild(opt);
      }
      ipSelect.value = preferredIp;
    }

    // Firewall
    const fw = s.firewall || {};
    if (!fw.supported) {
      firewallBadge.textContent = "N/A";
      firewallBadge.className = "pill pill-muted";
      firewallMessage.textContent = fw.message || "";
      firewallCmd.classList.add("hidden");
      allowFirewallBtn.classList.add("hidden");
    } else {
      firewallMessage.textContent = fw.message || "";
      if (fw.likely_blocking) {
        firewallBadge.textContent = "Action Recommended";
        firewallBadge.className = "pill pill-warn";
        firewallCmd.textContent = fw.command || "";
        firewallCmd.classList.remove("hidden");
        allowFirewallBtn.classList.remove("hidden");
      } else {
        firewallBadge.textContent = fw.rule_present ? "Allowed" : "Open";
        firewallBadge.className = "pill pill-running";
        firewallCmd.classList.add("hidden");
        allowFirewallBtn.classList.add("hidden");
      }
    }

    // Settings
    const st = s.settings || {};
    if (document.activeElement !== portInput) {
      portInput.value = String(st.preferred_port || 8080);
    }
    if (document.activeElement !== mdnsNameInput) {
      mdnsNameInput.value = st.mdns_name || "localflix";
    }
    allowDownloadsChk.checked = Boolean(st.allow_downloads);
    enableMdnsChk.checked = Boolean(st.enable_mdns);
    enableWatcherChk.checked = Boolean(st.enable_watcher);
    enableTranscodeChk.checked = Boolean(st.enable_ffmpeg_transcode);

    ffmpegInfo.textContent = s.ffmpeg_available
      ? "Optional FFmpeg/FFprobe detected on this machine."
      : "FFmpeg not installed (core direct streaming works without it).";

    if (s.last_error) {
      showBanner(s.last_error, false);
    }
  }

  startBtn.addEventListener("click", async () => {
    showBanner("", false);
    try {
      const s = await apiPost("/api/admin/start");
      renderStatus(s);
    } catch (err) {
      showBanner(err.message, false);
    }
  });

  stopBtn.addEventListener("click", async () => {
    showBanner("", false);
    try {
      const s = await apiPost("/api/admin/stop");
      renderStatus(s);
    } catch (err) {
      showBanner(err.message, false);
    }
  });

  setFolderBtn.addEventListener("click", async () => {
    showBanner("", false);
    try {
      const res = await apiPost("/api/admin/folder", { path: folderInput.value });
      renderStatus(res.status);
      showBanner(`Folder set (${res.total_videos} videos found).`, true);
    } catch (err) {
      showBanner(err.message, false);
    }
  });

  browseBtn.addEventListener("click", async () => {
    showBanner("", false);
    browseBtn.disabled = true;
    try {
      const res = await apiPost("/api/admin/pick-folder");
      if (res.status) renderStatus(res.status);
      if (!res.cancelled) {
        showBanner(`Folder selected (${res.total_videos} videos found).`, true);
      }
    } catch (err) {
      showBanner(err.message, false);
    } finally {
      browseBtn.disabled = false;
    }
  });

  rescanBtn.addEventListener("click", async () => {
    showBanner("", false);
    try {
      const res = await apiPost("/api/admin/rescan");
      renderStatus(res.status);
      showBanner(`Rescan complete: ${res.total_videos} videos indexed.`, true);
    } catch (err) {
      showBanner(err.message, false);
    }
  });

  regenTokenBtn.addEventListener("click", async () => {
    showBanner("", false);
    try {
      const res = await apiPost("/api/admin/regenerate-token");
      renderStatus(res.status);
      showBanner("Access token regenerated. Previous phone sessions are signed out.", true);
    } catch (err) {
      showBanner(err.message, false);
    }
  });

  refreshNetBtn.addEventListener("click", async () => {
    showBanner("", false);
    try {
      const res = await apiPost("/api/admin/refresh-network");
      renderStatus(res.status);
    } catch (err) {
      showBanner(err.message, false);
    }
  });

  copyLanBtn.addEventListener("click", async () => {
    if (!latestStatus || !latestStatus.lan_url_with_token) return;
    try {
      await navigator.clipboard.writeText(latestStatus.lan_url_with_token);
      showBanner("Phone / LAN URL copied to clipboard.", true);
    } catch (_err) {
      showBanner("Copy failed; select and copy the URL manually.", false);
    }
  });

  allowFirewallBtn.addEventListener("click", async () => {
    showBanner("", false);
    try {
      const res = await apiPost("/api/admin/firewall/allow");
      showBanner(res.message, res.ok);
    } catch (err) {
      showBanner(err.message, false);
    }
  });

  saveSettingsBtn.addEventListener("click", async () => {
    showBanner("", false);
    try {
      const res = await apiPost("/api/admin/settings", {
        preferred_port: Number(portInput.value) || 8080,
        preferred_ip: ipSelect.value || "",
        allow_downloads: allowDownloadsChk.checked,
        enable_mdns: enableMdnsChk.checked,
        mdns_name: mdnsNameInput.value || "localflix",
        enable_watcher: enableWatcherChk.checked,
        enable_ffmpeg_transcode: enableTranscodeChk.checked,
      });
      renderStatus(res.status);
      showBanner("Settings saved.", true);
    } catch (err) {
      showBanner(err.message, false);
    }
  });

  function connectSSE() {
    const es = new EventSource("/api/admin/events");
    es.addEventListener("status", (evt) => {
      sseIndicator.textContent = "Live";
      sseIndicator.className = "pill pill-running";
      try {
        renderStatus(JSON.parse(evt.data));
      } catch (_e) {
        // ignore malformed event
      }
    });
    es.onerror = () => {
      sseIndicator.textContent = "Reconnecting…";
      sseIndicator.className = "pill pill-warn";
    };
  }

  connectSSE();
})();
