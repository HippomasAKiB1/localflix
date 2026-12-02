(function () {
  "use strict";

  const STORAGE_KEY = "localflix_progress_v1";
  const PREFS_KEY = "localflix_prefs_v1";

  const el = (id) => document.getElementById(id);

  function getPrefs() {
    try {
      const raw = localStorage.getItem(PREFS_KEY);
      return raw ? JSON.parse(raw) : { resumeEnabled: true, autoplayNext: true };
    } catch (_e) {
      return { resumeEnabled: true, autoplayNext: true };
    }
  }

  function savePrefs(prefs) {
    try {
      localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
    } catch (_e) {
      // ignore storage quota errors
    }
  }

  function progressKey(item) {
    return `${item.id}:${item.size}:${item.mtime_ns}`;
  }

  function getAllProgress() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      return raw ? JSON.parse(raw) : {};
    } catch (_e) {
      return {};
    }
  }

  function getProgress(item) {
    if (!getPrefs().resumeEnabled) return null;
    const all = getAllProgress();
    return all[progressKey(item)] || null;
  }

  function saveProgress(item, currentTime, duration) {
    if (!getPrefs().resumeEnabled) return;
    if (!Number.isFinite(currentTime) || !Number.isFinite(duration) || duration <= 0) return;
    const all = getAllProgress();
    const ratio = currentTime / duration;
    all[progressKey(item)] = {
      id: item.id,
      name: item.name,
      ext: item.ext,
      size: item.size,
      mtime_ns: item.mtime_ns,
      position: currentTime,
      duration: duration,
      watched: ratio >= 0.9,
      updatedAt: Date.now(),
    };
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(all));
    } catch (_e) {
      // ignore storage quota errors
    }
  }

  function clearAllProgress() {
    try {
      localStorage.removeItem(STORAGE_KEY);
    } catch (_e) {
      // ignore
    }
  }

  function formatTime(sec) {
    if (!Number.isFinite(sec) || sec < 0) return "0:00";
    const total = Math.floor(sec);
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    if (h > 0) {
      return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
    }
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  class PlayerController {
    constructor(onCloseCallback, onOpenItemCallback) {
      this.onClose = onCloseCallback;
      this.onOpenItem = onOpenItemCallback;
      this.currentItem = null;
      this.wakeLock = null;
      this.lastSavedAt = 0;
      this.autoplayTimer = null;
      this.hudTimer = null;
      this.seeking = false;
      this.lastTapLeft = 0;
      this.lastTapRight = 0;
      this.singleTapTimer = null;
      this.lastTouchTs = 0;
      this.streamMode = "direct"; // "direct" | "remux" | "transcode"
      this.streamOffset = 0;
      this.activeSubtitleKey = "";
      this.audioChecked = false;
      this.subtitleOptions = [];

      this.playerView = el("playerView");
      this.stage = el("playerContainer");
      this.video = el("videoEl");
      this.titleEl = el("playerTitle");
      this.metaEl = el("playerMeta");
      this.downloadBtn = el("downloadBtn");

      this.centerPlayBtn = el("centerPlayBtn");
      this.centerPlayIcon = el("centerPlayIcon");
      this.centerPauseIcon = el("centerPauseIcon");
      this.playPauseBtn = el("playPauseBtn");
      this.btmPlayIcon = el("btmPlayIcon");
      this.btmPauseIcon = el("btmPauseIcon");

      this.rew10Btn = el("rew10Btn");
      this.fwd10Btn = el("fwd10Btn");
      this.muteBtn = el("muteBtn");
      this.volOnIcon = el("volOnIcon");
      this.volOffIcon = el("volOffIcon");
      this.volumeSlider = el("volumeSlider");

      this.subtitleBtn = el("subtitleBtn");
      this.subtitlePopover = el("subtitlePopover");
      this.subtitleList = el("subtitleList");
      this.subtitleHint = el("subtitleHint");

      this.speedBtn = el("speedBtn");
      this.settingsMenuBtn = el("settingsMenuBtn");
      this.settingsPopover = el("settingsPopover");
      this.speedChips = el("speedChips");
      this.modeList = el("modeList");
      this.modeHint = el("modeHint");

      this.pipBtn = el("pipBtn");
      this.fullscreenBtn = el("fullscreenBtn");
      this.fsEnterIcon = el("fsEnterIcon");
      this.fsExitIcon = el("fsExitIcon");

      this.seekSlider = el("seekSlider");
      this.bufferedBar = el("bufferedBar");
      this.playedBar = el("playedBar");
      this.timeDisplay = el("timeDisplay");
      this.spinner = el("spinnerOverlay");
      this.seekToast = el("seekToast");
      this.playerAlert = el("playerAlert");
      this.playerAlertText = el("playerAlertText");
      this.fixAudioBtn = el("fixAudioBtn");
      this.tryTranscodeBtn = el("tryTranscodeBtn");
      this.compatDetail = el("compatDetail");
      this.prevEpBtn = el("prevEpBtn");
      this.nextEpBtn = el("nextEpBtn");
      this.nextEpToast = el("nextEpisodeToast");
      this.nextEpLabel = el("nextEpisodeLabel");
      this.playNextNowBtn = el("playNextNowBtn");
      this.cancelNextBtn = el("cancelNextBtn");

      this._bindEvents();
    }

    _bindEvents() {
      el("backToLibraryBtn").addEventListener("click", () => this.close());
      this.centerPlayBtn.addEventListener("click", () => this.togglePlay());
      this.playPauseBtn.addEventListener("click", () => this.togglePlay());
      this.rew10Btn.addEventListener("click", () => this.seekBy(-10));
      this.fwd10Btn.addEventListener("click", () => this.seekBy(10));
      this.muteBtn.addEventListener("click", () => this.toggleMute());

      this.volumeSlider.addEventListener("input", () => {
        this.video.volume = Number(this.volumeSlider.value);
        this.video.muted = this.video.volume === 0;
        this._syncMuteIcons();
        this._bumpHud();
      });

      this.subtitleBtn.addEventListener("click", (evt) => {
        evt.stopPropagation();
        this._togglePopover("subtitles");
      });
      el("closeSubPopoverBtn").addEventListener("click", () => this._closePopovers());

      this.speedBtn.addEventListener("click", (evt) => {
        evt.stopPropagation();
        this._togglePopover("settings");
      });
      this.settingsMenuBtn.addEventListener("click", (evt) => {
        evt.stopPropagation();
        this._togglePopover("settings");
      });
      el("closeSettingsPopoverBtn").addEventListener("click", () => this._closePopovers());

      this.speedChips.addEventListener("click", (evt) => {
        const btn = evt.target.closest("[data-speed]");
        if (!btn) return;
        const rate = Number(btn.dataset.speed) || 1;
        this.setSpeed(rate);
      });

      this.fullscreenBtn.addEventListener("click", () => this.toggleFullscreen());
      document.addEventListener("fullscreenchange", () => this._syncFullscreenIcons());

      if (document.pictureInPictureEnabled) {
        this.pipBtn.classList.remove("hidden");
        this.pipBtn.addEventListener("click", () => this.togglePiP());
      }

      // Keep HUD alive while interacting with buttons/sliders without bubbling to tap zones
      for (const node of [
        this.stage.querySelector(".hud-top"),
        this.stage.querySelector(".hud-bottom"),
        this.subtitlePopover,
        this.settingsPopover,
      ]) {
        if (node) {
          node.addEventListener("click", (evt) => {
            evt.stopPropagation();
            this._bumpHud();
          });
        }
      }

      this.seekSlider.addEventListener("touchstart", (evt) => {
        evt.stopPropagation();
        this._showHudPinned();
      }, { passive: true });

      this.seekSlider.addEventListener("input", () => {
        this.seeking = true;
        const dur = this._totalDuration();
        const pct = Number(this.seekSlider.value) / 10;
        this.playedBar.style.width = `${pct}%`;
        const target = (Number(this.seekSlider.value) / 1000) * dur;
        this.timeDisplay.textContent = `${formatTime(target)} / ${formatTime(dur)}`;
        this._showHudPinned();
      });

      this.seekSlider.addEventListener("change", () => {
        const dur = this._totalDuration();
        const target = (Number(this.seekSlider.value) / 1000) * dur;
        this.seekTo(target);
        this.seeking = false;
        this._bumpHud();
      });

      el("tapLeftZone").addEventListener("click", (evt) => this._handleZoneTap(evt, "left", -10));
      el("tapRightZone").addEventListener("click", (evt) => this._handleZoneTap(evt, "right", 10));
      el("tapCenterZone").addEventListener("click", (evt) => {
        if (!this.subtitlePopover.classList.contains("hidden") || !this.settingsPopover.classList.contains("hidden")) {
          this._closePopovers();
          return;
        }
        if (this._isTouchEvent(evt)) {
          this._toggleHud();
        } else {
          this.togglePlay();
          this._bumpHud();
        }
      });

      // Record touch timestamp without mutating HUD state; only bump HUD on mouse hover
      this.stage.addEventListener("touchstart", () => {
        this.lastTouchTs = Date.now();
      }, { passive: true });
      this.stage.addEventListener("pointermove", (evt) => {
        if (evt.pointerType === "mouse") {
          this._bumpHud();
        }
      });

      this.fixAudioBtn.addEventListener("click", () => this.switchStreamMode("remux"));
      this.tryTranscodeBtn.addEventListener("click", () => this.switchStreamMode("transcode"));

      this.playNextNowBtn.addEventListener("click", () => this._playNextEpisode());
      this.cancelNextBtn.addEventListener("click", () => this._cancelAutoplay());

      // Video events
      this.video.addEventListener("play", () => {
        this._syncPlayIcons(true);
        this._requestWakeLock();
        this._bumpHud();
      });

      this.video.addEventListener("pause", () => {
        this._syncPlayIcons(false);
        this._releaseWakeLock();
        this._showHudPinned();
        if (this.currentItem) {
          saveProgress(this.currentItem, this.video.currentTime, this.video.duration);
        }
      });

      this.video.addEventListener("waiting", () => this.spinner.classList.remove("hidden"));
      this.video.addEventListener("playing", () => this.spinner.classList.add("hidden"));
      this.video.addEventListener("canplay", () => this.spinner.classList.add("hidden"));
      this.video.addEventListener("timeupdate", () => this._onTimeUpdate());
      this.video.addEventListener("progress", () => this._updateBuffered());
      this.video.addEventListener("ended", () => this._onEnded());
      this.video.addEventListener("error", () => this._onVideoError());

      document.addEventListener("keydown", (evt) => {
        if (this.playerView.classList.contains("hidden")) return;
        const tag = evt.target && evt.target.tagName ? evt.target.tagName.toLowerCase() : "";
        if (tag === "input" || tag === "select" || tag === "textarea") return;

        if (evt.code === "Space" || evt.key === "k" || evt.key === "K") {
          evt.preventDefault();
          this.togglePlay();
        } else if (evt.code === "ArrowLeft") {
          evt.preventDefault();
          this.seekBy(-10);
        } else if (evt.code === "ArrowRight") {
          evt.preventDefault();
          this.seekBy(10);
        } else if (evt.code === "ArrowUp") {
          evt.preventDefault();
          this.video.volume = Math.min(1, this.video.volume + 0.1);
          this.video.muted = false;
          this.volumeSlider.value = String(this.video.volume);
          this._syncMuteIcons();
        } else if (evt.code === "ArrowDown") {
          evt.preventDefault();
          this.video.volume = Math.max(0, this.video.volume - 0.1);
          this.volumeSlider.value = String(this.video.volume);
          this._syncMuteIcons();
        } else if (evt.key === "f" || evt.key === "F") {
          evt.preventDefault();
          this.toggleFullscreen();
        } else if (evt.key === "m" || evt.key === "M") {
          evt.preventDefault();
          this.toggleMute();
        } else if (evt.key === "c" || evt.key === "C") {
          evt.preventDefault();
          this._cycleSubtitles();
        } else if (evt.key === "Escape" && !document.fullscreenElement) {
          this.close();
        }
      });

      window.addEventListener("pagehide", () => {
        if (this.currentItem) {
          saveProgress(this.currentItem, this.video.currentTime, this.video.duration);
        }
      });
    }

    async open(itemId) {
      this._cancelAutoplay();
      this._closePopovers();
      this.playerAlert.classList.add("hidden");
      this.spinner.classList.remove("hidden");
      this.streamMode = "direct";
      this.streamOffset = 0;
      this.audioChecked = false;
      this._showHudPinned();

      const resp = await fetch(`/api/media/${encodeURIComponent(itemId)}`);
      if (resp.status === 401) {
        window.location.href = "/";
        return;
      }
      const item = await resp.json();
      if (!resp.ok) {
        this.playerView.classList.remove("hidden");
        this.playerAlertText.textContent = item.detail || "Could not load video.";
        this.playerAlert.classList.remove("hidden");
        this.spinner.classList.add("hidden");
        return;
      }

      this.currentItem = item;
      this.titleEl.textContent = item.name;
      const sizeMb = (item.size / (1024 * 1024)).toFixed(1);
      this.metaEl.textContent = `${item.ext.replace(".", "").toUpperCase()} · ${sizeMb} MB`;
      this.compatDetail.textContent = item.compatibility ? item.compatibility.reason : "";

      if (item.allow_downloads) {
        this.downloadBtn.href = `/stream/${item.id}?download=1`;
        this.downloadBtn.classList.remove("hidden");
      } else {
        this.downloadBtn.classList.add("hidden");
      }

      this.fixAudioBtn.classList.toggle("hidden", !item.ffmpeg_transcode_available);
      this.tryTranscodeBtn.classList.toggle("hidden", !item.ffmpeg_transcode_available);

      const adj = item.adjacent || {};
      this.prevEpBtn.classList.toggle("hidden", !adj.prev);
      this.nextEpBtn.classList.toggle("hidden", !adj.next);
      this.prevEpBtn.onclick = adj.prev ? () => this.onOpenItem(adj.prev.id) : null;
      this.nextEpBtn.onclick = adj.next ? () => this.onOpenItem(adj.next.id) : null;

      this._buildSubtitleOptions(item);

      const audioCodec = item.codec_info && item.codec_info.audio_codec
        ? String(item.codec_info.audio_codec).toLowerCase()
        : "";
      const needsAudioRemux = ["ac3", "eac3", "dts", "truehd"].includes(audioCodec);

      if (needsAudioRemux && item.ffmpeg_transcode_available) {
        this.streamMode = "remux";
        this.audioChecked = true;
      } else if (needsAudioRemux) {
        this.audioChecked = true;
        this._showSilentAudioNotice(audioCodec);
      }

      this._renderModeMenu(item);

      this.video.pause();
      this.video.muted = false;
      this.video.volume = Number(this.volumeSlider.value) || 1;
      this._syncMuteIcons();

      this.video.src =
        this.streamMode === "remux"
          ? `/stream/${item.id}/transcode?mode=remux`
          : `/stream/${item.id}`;
      this.video.playbackRate = Number(this.speedBtn.dataset.rate) || 1;
      this.video.load();

      const saved = getProgress(item);
      if (saved && saved.position > 5 && !saved.watched) {
        this.video.addEventListener(
          "loadedmetadata",
          () => {
            if (saved.position < this.video.duration - 5) {
              this.video.currentTime = saved.position;
              this._showSeekToast(`Resumed at ${formatTime(saved.position)}`);
            }
          },
          { once: true }
        );
      }

      this._setupMediaSession(item);
      this.playerView.classList.remove("hidden");
      this.video.play().catch(() => {
        this._syncPlayIcons(false);
        this.spinner.classList.add("hidden");
      });
    }

    switchStreamMode(mode, startAt) {
      if (!this.currentItem) return;
      const resumeAt = typeof startAt === "number"
        ? startAt
        : this.streamOffset + (this.video.currentTime || 0);
      this.streamMode = mode;
      this.streamOffset = mode === "direct" ? 0 : resumeAt;
      this.audioChecked = false;
      this.playerAlert.classList.add("hidden");
      this.spinner.classList.remove("hidden");

      if (mode === "direct") {
        this.video.src = `/stream/${this.currentItem.id}`;
        if (resumeAt > 0) {
          this.video.addEventListener(
            "loadedmetadata",
            () => {
              this.video.currentTime = resumeAt;
            },
            { once: true }
          );
        }
      } else if (mode === "remux") {
        this.video.src = `/stream/${this.currentItem.id}/transcode?mode=remux&start=${resumeAt.toFixed(1)}`;
      } else {
        this.video.src = `/stream/${this.currentItem.id}/transcode?mode=transcode&start=${resumeAt.toFixed(1)}`;
      }
      this.video.load();
      this.video.play().catch(() => {});
      this._renderModeMenu(this.currentItem);
      this._closePopovers();
    }

    _buildSubtitleOptions(item) {
      this.subtitleOptions = [];
      const seenUrls = new Set();

      for (const s of item.subtitles || []) {
        const url = `/api/subtitles/${encodeURIComponent(s.id)}`;
        seenUrls.add(url);
        this.subtitleOptions.push({
          key: `ext:${s.id}`,
          url,
          label: s.language_hint ? `${s.name} (${s.language_hint})` : `${s.name} (Matched)`,
          supported: true,
        });
      }

      for (const emb of item.embedded_subtitles || []) {
        this.subtitleOptions.push({
          key: `emb:${emb.index}`,
          url: emb.url,
          label: emb.label,
          supported: Boolean(emb.supported),
        });
      }

      for (const s of item.all_subtitles || []) {
        const url = `/api/subtitles/${encodeURIComponent(s.id)}`;
        if (seenUrls.has(url)) continue;
        this.subtitleOptions.push({
          key: `lib:${s.id}`,
          url,
          label: s.folder ? `${s.folder}/${s.name}` : s.name,
          supported: true,
        });
      }

      const firstSupported = this.subtitleOptions.find((o) => o.supported);
      if (firstSupported && (item.subtitles.length > 0 || (item.embedded_subtitles || []).length > 0)) {
        this.selectSubtitle(firstSupported.key);
      } else {
        this.selectSubtitle("");
      }
    }

    selectSubtitle(key) {
      this.activeSubtitleKey = key;
      for (const t of Array.from(this.video.querySelectorAll("track"))) {
        t.remove();
      }
      for (const tt of Array.from(this.video.textTracks || [])) {
        tt.mode = "disabled";
      }

      const chosen = this.subtitleOptions.find((o) => o.key === key && o.supported);
      if (chosen) {
        const track = document.createElement("track");
        track.kind = "subtitles";
        track.label = chosen.label;
        track.src = chosen.url;
        track.default = true;
        track.addEventListener("load", () => {
          if (track.track) track.track.mode = "showing";
        });
        this.video.appendChild(track);
        if (track.track) track.track.mode = "showing";
        setTimeout(() => {
          if (track.track && this.activeSubtitleKey === key) {
            track.track.mode = "showing";
          }
        }, 120);
        this.subtitleBtn.classList.add("active");
      } else {
        this.subtitleBtn.classList.remove("active");
      }
      this._renderSubtitleMenu();
    }

    _renderSubtitleMenu() {
      this.subtitleList.innerHTML = "";

      const makeRow = (label, key, disabled) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `pop-item ${this.activeSubtitleKey === key ? "active" : ""}`;
        btn.disabled = Boolean(disabled);
        const span = document.createElement("span");
        span.textContent = label;
        btn.appendChild(span);
        if (this.activeSubtitleKey === key) {
          const check = document.createElement("span");
          check.textContent = "✓";
          btn.appendChild(check);
        }
        btn.addEventListener("click", () => {
          this.selectSubtitle(key);
          this._closePopovers();
        });
        return btn;
      };

      this.subtitleList.appendChild(makeRow("Off", "", false));
      for (const opt of this.subtitleOptions) {
        this.subtitleList.appendChild(makeRow(opt.label, opt.key, !opt.supported));
      }

      if (this.subtitleOptions.length === 0) {
        this.subtitleHint.textContent =
          "No external .srt/.vtt or supported embedded subtitle tracks were found for this video.";
        this.subtitleHint.classList.remove("hidden");
      } else {
        this.subtitleHint.classList.add("hidden");
      }
    }

    _renderModeMenu(item) {
      this.modeList.innerHTML = "";
      const canFfmpeg = Boolean(item && item.ffmpeg_transcode_available);

      const modes = [
        { id: "direct", label: "Direct Stream (Original)", disabled: false },
        { id: "remux", label: "Fix Audio (FFmpeg AAC Remux)", disabled: !canFfmpeg },
        { id: "transcode", label: "Full Compatibility (FFmpeg H.264/AAC)", disabled: !canFfmpeg },
      ];

      for (const m of modes) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `pop-item ${this.streamMode === m.id ? "active" : ""}`;
        btn.disabled = m.disabled;
        const lbl = document.createElement("span");
        lbl.textContent = m.label;
        btn.appendChild(lbl);
        if (this.streamMode === m.id) {
          const chk = document.createElement("span");
          chk.textContent = "✓";
          btn.appendChild(chk);
        }
        btn.addEventListener("click", () => this.switchStreamMode(m.id));
        this.modeList.appendChild(btn);
      }

      if (canFfmpeg) {
        this.modeHint.textContent = "Audio Remux converts AC-3/DTS audio to AAC using minimal CPU.";
      } else if (item && item.ffmpeg_installed) {
        this.modeHint.textContent =
          "FFmpeg is installed but conversion is disabled in the Host Dashboard settings.";
      } else {
        this.modeHint.textContent =
          "Optional FFmpeg is not installed on the host PC; playing original stream directly.";
      }
    }

    _togglePopover(which) {
      if (which === "subtitles") {
        this.settingsPopover.classList.add("hidden");
        const nowOpen = this.subtitlePopover.classList.toggle("hidden");
        if (!nowOpen) this._showHudPinned();
      } else {
        this.subtitlePopover.classList.add("hidden");
        const nowOpen = this.settingsPopover.classList.toggle("hidden");
        if (!nowOpen) this._showHudPinned();
      }
    }

    _closePopovers() {
      this.subtitlePopover.classList.add("hidden");
      this.settingsPopover.classList.add("hidden");
      this._bumpHud();
    }

    _cycleSubtitles() {
      const supported = this.subtitleOptions.filter((o) => o.supported);
      if (supported.length === 0) return;
      const keys = ["", ...supported.map((o) => o.key)];
      const curIdx = keys.indexOf(this.activeSubtitleKey);
      const nextKey = keys[(curIdx + 1) % keys.length];
      this.selectSubtitle(nextKey);
      const chosen = supported.find((o) => o.key === nextKey);
      this._showSeekToast(chosen ? `Subtitles: ${chosen.label}` : "Subtitles: Off");
    }

    setSpeed(rate) {
      this.video.playbackRate = rate;
      this.speedBtn.dataset.rate = String(rate);
      this.speedBtn.textContent = `${rate}×`;
      for (const chip of Array.from(this.speedChips.querySelectorAll("[data-speed]"))) {
        chip.classList.toggle("active", Number(chip.dataset.speed) === rate);
      }
      this._closePopovers();
    }

    close() {
      this._cancelAutoplay();
      this._closePopovers();
      clearTimeout(this.hudTimer);
      if (this.currentItem) {
        saveProgress(this.currentItem, this.video.currentTime, this.video.duration);
      }
      this.video.pause();
      this.video.removeAttribute("src");
      this.video.load();
      this._releaseWakeLock();
      this.playerView.classList.add("hidden");
      this.currentItem = null;
      this.onClose();
    }

    togglePlay() {
      if (this.video.paused) {
        this.video.play().catch(() => {});
      } else {
        this.video.pause();
      }
    }

    _syncPlayIcons(playing) {
      this.centerPlayIcon.classList.toggle("hidden", playing);
      this.centerPauseIcon.classList.toggle("hidden", !playing);
      this.btmPlayIcon.classList.toggle("hidden", playing);
      this.btmPauseIcon.classList.toggle("hidden", !playing);
    }

    _totalDuration() {
      const vd = this.video.duration;
      if (Number.isFinite(vd) && vd > 0) {
        return this.streamMode === "direct" ? vd : Math.max(vd + this.streamOffset, (this.currentItem && this.currentItem.duration) || 0);
      }
      return (this.currentItem && this.currentItem.duration) || 0;
    }

    seekTo(targetSeconds) {
      const dur = this._totalDuration();
      const clamped = Math.max(0, dur > 0 ? Math.min(dur, targetSeconds) : targetSeconds);
      if (this.streamMode === "direct") {
        this.video.currentTime = clamped;
      } else {
        this.switchStreamMode(this.streamMode, clamped);
      }
    }

    seekBy(delta) {
      const cur = this.streamOffset + (this.video.currentTime || 0);
      this.seekTo(cur + delta);
      this._showSeekToast(delta > 0 ? `+${delta}s` : `${delta}s`);
      this._bumpHud();
    }

    _isTouchEvent(evt) {
      if (evt && evt.pointerType) {
        return evt.pointerType !== "mouse";
      }
      return Date.now() - this.lastTouchTs < 700 || window.matchMedia("(pointer: coarse)").matches;
    }

    _handleZoneTap(evt, side, delta) {
      const now = Date.now();
      const prev = side === "left" ? this.lastTapLeft : this.lastTapRight;
      if (side === "left") this.lastTapLeft = now;
      else this.lastTapRight = now;

      if (now - prev < 280) {
        clearTimeout(this.singleTapTimer);
        this.singleTapTimer = null;
        this.seekBy(delta);
        return;
      }

      if (this._isTouchEvent(evt)) {
        clearTimeout(this.singleTapTimer);
        this.singleTapTimer = setTimeout(() => {
          this.singleTapTimer = null;
          this._toggleHud();
        }, 230);
      } else {
        this.togglePlay();
      }
    }

    toggleMute() {
      this.video.muted = !this.video.muted;
      this._syncMuteIcons();
      this._bumpHud();
    }

    _syncMuteIcons() {
      const muted = this.video.muted || this.video.volume === 0;
      this.volOnIcon.classList.toggle("hidden", muted);
      this.volOffIcon.classList.toggle("hidden", !muted);
    }

    async togglePiP() {
      try {
        if (document.pictureInPictureElement) {
          await document.exitPictureInPicture();
        } else {
          await this.video.requestPictureInPicture();
        }
      } catch (_e) {
        // ignore unsupported PiP error
      }
    }

    async toggleFullscreen() {
      try {
        if (document.fullscreenElement) {
          await document.exitFullscreen();
          if (screen.orientation && screen.orientation.unlock) {
            try { screen.orientation.unlock(); } catch (_err) {}
          }
          return;
        }
        if (this.stage.requestFullscreen) {
          await this.stage.requestFullscreen();
          if (screen.orientation && screen.orientation.lock) {
            try { await screen.orientation.lock("landscape"); } catch (_err) {}
          }
          return;
        }
        if (this.video.webkitEnterFullscreen) {
          this.video.webkitEnterFullscreen();
          this._showSeekToast(window.LocalFlixI18n.t("iosFullscreenNote"));
        }
      } catch (_e) {
        if (this.video.webkitEnterFullscreen) {
          this.video.webkitEnterFullscreen();
        }
      }
    }

    _syncFullscreenIcons() {
      const isFs = Boolean(document.fullscreenElement);
      this.fsEnterIcon.classList.toggle("hidden", isFs);
      this.fsExitIcon.classList.toggle("hidden", !isFs);
      if (!isFs && screen.orientation && screen.orientation.unlock) {
        try { screen.orientation.unlock(); } catch (_err) {}
      }
    }

    _showHudPinned() {
      clearTimeout(this.hudTimer);
      this.stage.classList.add("hud-visible");
    }

    _toggleHud() {
      if (this.stage.classList.contains("hud-visible")) {
        clearTimeout(this.hudTimer);
        this.stage.classList.remove("hud-visible");
      } else {
        this._bumpHud();
      }
    }

    _bumpHud() {
      this.stage.classList.add("hud-visible");
      clearTimeout(this.hudTimer);
      const popoverOpen =
        !this.subtitlePopover.classList.contains("hidden") ||
        !this.settingsPopover.classList.contains("hidden");
      if (!this.video.paused && !popoverOpen) {
        this.hudTimer = setTimeout(() => {
          this.stage.classList.remove("hud-visible");
        }, 3200);
      }
    }

    _showSeekToast(msg) {
      this.seekToast.textContent = msg;
      this.seekToast.classList.remove("hidden");
      clearTimeout(this._toastTimer);
      this._toastTimer = setTimeout(() => this.seekToast.classList.add("hidden"), 950);
    }

    _onTimeUpdate() {
      const cur = this.streamOffset + (this.video.currentTime || 0);
      const dur = this._totalDuration();
      if (!this.seeking && dur > 0) {
        const pct = Math.min(100, (cur / dur) * 100);
        this.seekSlider.value = String(Math.round((cur / dur) * 1000));
        this.playedBar.style.width = `${pct}%`;
        this.timeDisplay.textContent = `${formatTime(cur)} / ${formatTime(dur)}`;
      } else if (!this.seeking) {
        this.timeDisplay.textContent = `${formatTime(cur)} / --:--`;
      }

      // Detect silent audio tracks (e.g. AC-3 / DTS in Chrome/Android) after 2s of playback
      if (!this.audioChecked && this.streamMode === "direct" && cur >= 2.0 && !this.video.paused) {
        this.audioChecked = true;
        const decodedAudio = this.video.webkitAudioDecodedByteCount;
        const hasAudioTracks = this.video.audioTracks ? this.video.audioTracks.length > 0 : true;
        if ((typeof decodedAudio === "number" && decodedAudio === 0) || !hasAudioTracks) {
          this._showSilentAudioNotice();
        }
      }

      const now = Date.now();
      if (this.currentItem && now - this.lastSavedAt > 3000) {
        this.lastSavedAt = now;
        saveProgress(this.currentItem, cur, dur);
      }
    }

    _showSilentAudioNotice(detectedCodec) {
      if (!this.currentItem) return;
      const codecNote = detectedCodec ? ` (${detectedCodec.toUpperCase()})` : "";
      if (this.currentItem.ffmpeg_transcode_available) {
        this.playerAlertText.textContent =
          `Unsupported audio${codecNote} detected. Tap Fix Audio (Remux) to convert audio to AAC.`;
      } else if (this.currentItem.ffmpeg_installed) {
        this.playerAlertText.textContent =
          `Unsupported audio${codecNote} detected. Enable FFmpeg conversion in Host Dashboard Settings, then tap Fix Audio.`;
      } else {
        this.playerAlertText.textContent =
          `No audio${codecNote}: phone browsers cannot decode AC-3/DTS audio natively. Install FFmpeg on the laptop (winget install Gyan.FFmpeg) and enable FFmpeg conversion in Host Settings, or use MP4 (H.264 + AAC).`;
      }
      this.playerAlert.classList.remove("hidden");
    }

    _updateBuffered() {
      const dur = this.video.duration || 0;
      if (dur <= 0 || !this.video.buffered || this.video.buffered.length === 0) {
        this.bufferedBar.style.width = "0%";
        return;
      }
      const end = this.video.buffered.end(this.video.buffered.length - 1);
      this.bufferedBar.style.width = `${Math.min(100, (end / dur) * 100)}%`;
    }

    _onEnded() {
      this._releaseWakeLock();
      this._showHudPinned();
      if (this.currentItem) {
        saveProgress(this.currentItem, this.video.duration, this.video.duration);
      }
      const nextEp = this.currentItem && this.currentItem.adjacent && this.currentItem.adjacent.next;
      if (nextEp && getPrefs().autoplayNext) {
        let secs = 5;
        this.nextEpLabel.textContent = `Up next in ${secs}s: ${nextEp.name}`;
        this.nextEpToast.classList.remove("hidden");
        this.autoplayTimer = setInterval(() => {
          secs -= 1;
          if (secs <= 0) {
            this._playNextEpisode();
          } else {
            this.nextEpLabel.textContent = `Up next in ${secs}s: ${nextEp.name}`;
          }
        }, 1000);
      }
    }

    _playNextEpisode() {
      const nextEp = this.currentItem && this.currentItem.adjacent && this.currentItem.adjacent.next;
      this._cancelAutoplay();
      if (nextEp) this.onOpenItem(nextEp.id);
    }

    _cancelAutoplay() {
      if (this.autoplayTimer) {
        clearInterval(this.autoplayTimer);
        this.autoplayTimer = null;
      }
      this.nextEpToast.classList.add("hidden");
    }

    _onVideoError() {
      this.spinner.classList.add("hidden");
      this._showHudPinned();
      const err = this.video.error;
      let msg = window.LocalFlixI18n.t("codecUnsupported");
      if (err && err.code === 2) {
        msg = window.LocalFlixI18n.t("networkError");
      }
      this.playerAlertText.textContent = msg;
      this.playerAlert.classList.remove("hidden");
    }

    async _requestWakeLock() {
      if (!("wakeLock" in navigator) || this.wakeLock) return;
      try {
        this.wakeLock = await navigator.wakeLock.request("screen");
        this.wakeLock.addEventListener("release", () => {
          this.wakeLock = null;
        });
      } catch (_e) {
        // Wake lock optional
      }
    }

    async _releaseWakeLock() {
      if (this.wakeLock) {
        try {
          await this.wakeLock.release();
        } catch (_e) {
          // ignore
        }
        this.wakeLock = null;
      }
    }

    _setupMediaSession(item) {
      if (!("mediaSession" in navigator)) return;
      try {
        navigator.mediaSession.metadata = new MediaMetadata({
          title: item.name,
          artist: "LocalFlix",
        });
        navigator.mediaSession.setActionHandler("play", () => this.video.play());
        navigator.mediaSession.setActionHandler("pause", () => this.video.pause());
        navigator.mediaSession.setActionHandler("seekbackward", () => this.seekBy(-10));
        navigator.mediaSession.setActionHandler("seekforward", () => this.seekBy(10));
        const adj = item.adjacent || {};
        navigator.mediaSession.setActionHandler(
          "previoustrack",
          adj.prev ? () => this.onOpenItem(adj.prev.id) : null
        );
        navigator.mediaSession.setActionHandler(
          "nexttrack",
          adj.next ? () => this.onOpenItem(adj.next.id) : null
        );
      } catch (_e) {
        // ignore unsupported mediaSession actions
      }
    }
  }

  window.LocalFlixStorage = {
    getPrefs,
    savePrefs,
    getAllProgress,
    getProgress,
    clearAllProgress,
  };
  window.LocalFlixPlayerController = PlayerController;
})();
