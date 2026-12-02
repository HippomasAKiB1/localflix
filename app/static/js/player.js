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
      this.seeking = false;
      this.lastTapLeft = 0;
      this.lastTapRight = 0;

      this.playerView = el("playerView");
      this.stage = el("playerContainer");
      this.video = el("videoEl");
      this.titleEl = el("playerTitle");
      this.metaEl = el("playerMeta");
      this.downloadBtn = el("downloadBtn");
      this.playPauseBtn = el("playPauseBtn");
      this.rew10Btn = el("rew10Btn");
      this.fwd10Btn = el("fwd10Btn");
      this.muteBtn = el("muteBtn");
      this.volumeSlider = el("volumeSlider");
      this.speedSelect = el("speedSelect");
      this.subtitleSelect = el("subtitleSelect");
      this.pipBtn = el("pipBtn");
      this.fullscreenBtn = el("fullscreenBtn");
      this.seekSlider = el("seekSlider");
      this.bufferedBar = el("bufferedBar");
      this.timeDisplay = el("timeDisplay");
      this.spinner = el("spinnerOverlay");
      this.seekToast = el("seekToast");
      this.playerAlert = el("playerAlert");
      this.playerAlertText = el("playerAlertText");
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
      this.playPauseBtn.addEventListener("click", () => this.togglePlay());
      this.rew10Btn.addEventListener("click", () => this.seekBy(-10));
      this.fwd10Btn.addEventListener("click", () => this.seekBy(10));
      this.muteBtn.addEventListener("click", () => this.toggleMute());

      this.volumeSlider.addEventListener("input", () => {
        this.video.volume = Number(this.volumeSlider.value);
        this.video.muted = this.video.volume === 0;
        this._syncMuteLabel();
      });

      this.speedSelect.addEventListener("change", () => {
        this.video.playbackRate = Number(this.speedSelect.value) || 1;
      });

      this.subtitleSelect.addEventListener("change", () => {
        this.selectSubtitle(this.subtitleSelect.value);
      });

      this.fullscreenBtn.addEventListener("click", () => this.toggleFullscreen());
      if (document.pictureInPictureEnabled) {
        this.pipBtn.classList.remove("hidden");
        this.pipBtn.addEventListener("click", () => this.togglePiP());
      }

      this.seekSlider.addEventListener("input", () => {
        this.seeking = true;
        const dur = this.video.duration || 0;
        const target = (Number(this.seekSlider.value) / 1000) * dur;
        this.timeDisplay.textContent = `${formatTime(target)} / ${formatTime(dur)}`;
      });

      this.seekSlider.addEventListener("change", () => {
        const dur = this.video.duration || 0;
        this.video.currentTime = (Number(this.seekSlider.value) / 1000) * dur;
        this.seeking = false;
      });

      el("tapLeftZone").addEventListener("click", () => this._handleDoubleTap("left", -10));
      el("tapRightZone").addEventListener("click", () => this._handleDoubleTap("right", 10));

      this.tryTranscodeBtn.addEventListener("click", () => {
        if (!this.currentItem) return;
        this.playerAlert.classList.add("hidden");
        this.video.src = `/stream/${this.currentItem.id}/transcode`;
        this.video.load();
        this.video.play().catch(() => {});
      });

      this.playNextNowBtn.addEventListener("click", () => this._playNextEpisode());
      this.cancelNextBtn.addEventListener("click", () => this._cancelAutoplay());

      // Video lifecycle
      this.video.addEventListener("play", () => {
        this.playPauseBtn.textContent = "Pause";
        this._requestWakeLock();
      });

      this.video.addEventListener("pause", () => {
        this.playPauseBtn.textContent = "Play";
        this._releaseWakeLock();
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
          this.volumeSlider.value = String(this.video.volume);
        } else if (evt.code === "ArrowDown") {
          evt.preventDefault();
          this.video.volume = Math.max(0, this.video.volume - 0.1);
          this.volumeSlider.value = String(this.video.volume);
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
      this.playerAlert.classList.add("hidden");
      this.spinner.classList.remove("hidden");

      const resp = await fetch(`/api/media/${encodeURIComponent(itemId)}`);
      if (resp.status === 401) {
        window.location.reload();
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
      this.metaEl.textContent = `${item.ext.toUpperCase()} · ${sizeMb} MB`;
      this.compatDetail.textContent = item.compatibility ? item.compatibility.reason : "";

      if (item.allow_downloads) {
        this.downloadBtn.href = `/stream/${item.id}?download=1`;
        this.downloadBtn.classList.remove("hidden");
      } else {
        this.downloadBtn.classList.add("hidden");
      }

      if (item.ffmpeg_transcode_available) {
        this.tryTranscodeBtn.classList.remove("hidden");
      } else {
        this.tryTranscodeBtn.classList.add("hidden");
      }

      // Adjacent episodes
      const adj = item.adjacent || {};
      this.prevEpBtn.classList.toggle("hidden", !adj.prev);
      this.nextEpBtn.classList.toggle("hidden", !adj.next);
      this.prevEpBtn.onclick = adj.prev ? () => this.onOpenItem(adj.prev.id) : null;
      this.nextEpBtn.onclick = adj.next ? () => this.onOpenItem(adj.next.id) : null;

      // Subtitles dropdown (auto-detected first, then all root subtitles)
      this._populateSubtitles(item);

      this.video.pause();
      this.video.src = `/stream/${item.id}`;
      this.video.playbackRate = Number(this.speedSelect.value) || 1;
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
        this.playPauseBtn.textContent = "Play";
        this.spinner.classList.add("hidden");
      });
    }

    _populateSubtitles(item) {
      // Remove existing <track> nodes
      for (const t of Array.from(this.video.querySelectorAll("track"))) {
        t.remove();
      }
      this.subtitleSelect.innerHTML = "";
      const offOpt = document.createElement("option");
      offOpt.value = "";
      offOpt.textContent = "Subtitles: Off";
      this.subtitleSelect.appendChild(offOpt);

      const sidecars = item.subtitles || [];
      const seenIds = new Set();
      for (const s of sidecars) {
        seenIds.add(s.id);
        const opt = document.createElement("option");
        opt.value = s.id;
        opt.textContent = s.language_hint ? `${s.name} (${s.language_hint})` : `${s.name} (Matched)`;
        this.subtitleSelect.appendChild(opt);
      }

      const others = (item.all_subtitles || []).filter((s) => !seenIds.has(s.id));
      if (others.length > 0) {
        const grp = document.createElement("optgroup");
        grp.label = "Other subtitles in library";
        for (const s of others) {
          const opt = document.createElement("option");
          opt.value = s.id;
          opt.textContent = s.folder ? `${s.folder}/${s.name}` : s.name;
          grp.appendChild(opt);
        }
        this.subtitleSelect.appendChild(grp);
      }

      if (sidecars.length > 0) {
        this.subtitleSelect.value = sidecars[0].id;
        this.selectSubtitle(sidecars[0].id);
      }
    }

    selectSubtitle(subId) {
      for (const t of Array.from(this.video.querySelectorAll("track"))) {
        t.remove();
      }
      if (!subId) return;
      const track = document.createElement("track");
      track.kind = "subtitles";
      track.label = "Subtitle";
      track.src = `/api/subtitles/${encodeURIComponent(subId)}`;
      track.default = true;
      this.video.appendChild(track);
      if (this.video.textTracks && this.video.textTracks[0]) {
        this.video.textTracks[0].mode = "showing";
      }
    }

    _cycleSubtitles() {
      const opts = Array.from(this.subtitleSelect.options);
      if (opts.length <= 1) return;
      const nextIdx = (this.subtitleSelect.selectedIndex + 1) % opts.length;
      this.subtitleSelect.selectedIndex = nextIdx;
      this.selectSubtitle(this.subtitleSelect.value);
    }

    close() {
      this._cancelAutoplay();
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

    seekBy(delta) {
      const dur = this.video.duration || 0;
      const next = Math.max(0, Math.min(dur || Number.MAX_SAFE_INTEGER, this.video.currentTime + delta));
      this.video.currentTime = next;
      this._showSeekToast(delta > 0 ? `+${delta}s` : `${delta}s`);
    }

    _handleDoubleTap(side, delta) {
      const now = Date.now();
      if (side === "left") {
        if (now - this.lastTapLeft < 320) this.seekBy(delta);
        this.lastTapLeft = now;
      } else {
        if (now - this.lastTapRight < 320) this.seekBy(delta);
        this.lastTapRight = now;
      }
    }

    toggleMute() {
      this.video.muted = !this.video.muted;
      this._syncMuteLabel();
    }

    _syncMuteLabel() {
      this.muteBtn.textContent = this.video.muted || this.video.volume === 0 ? "Unmute" : "Mute";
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
          return;
        }
        if (this.stage.requestFullscreen) {
          await this.stage.requestFullscreen();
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

    _showSeekToast(msg) {
      this.seekToast.textContent = msg;
      this.seekToast.classList.remove("hidden");
      clearTimeout(this._toastTimer);
      this._toastTimer = setTimeout(() => this.seekToast.classList.add("hidden"), 900);
    }

    _onTimeUpdate() {
      const cur = this.video.currentTime || 0;
      const dur = this.video.duration || 0;
      if (!this.seeking && dur > 0) {
        this.seekSlider.value = String(Math.round((cur / dur) * 1000));
        this.timeDisplay.textContent = `${formatTime(cur)} / ${formatTime(dur)}`;
      }
      const now = Date.now();
      if (this.currentItem && now - this.lastSavedAt > 3000) {
        this.lastSavedAt = now;
        saveProgress(this.currentItem, cur, dur);
      }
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
