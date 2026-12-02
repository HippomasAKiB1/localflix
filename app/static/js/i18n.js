(function () {
  "use strict";

  const MESSAGES = {
    en: {
      emptyTitle: "No videos found",
      emptySearch: "No videos match your search.",
      emptyFolder: "This folder has no supported video files.",
      codecUnsupported:
        "Your browser could not play this file's video or audio codec directly. MP4 (H.264 + AAC) plays most reliably across phones.",
      silentAudioTranscodeReady:
        "Video is playing with no decoded audio (likely AC-3 or DTS). Tap Fix Audio (Remux) to convert audio to AAC.",
      silentAudioNeedsToggle:
        "Video is playing with no decoded audio (likely AC-3 or DTS). Enable FFmpeg conversion in Host Dashboard Settings, then tap Fix Audio.",
      silentAudioNoFfmpeg:
        "No audio decoded — this video likely uses AC-3/DTS audio, which phone browsers do not decode natively. Install optional FFmpeg on the host laptop and enable Compatibility Mode, or use MP4 (H.264 + AAC).",
      networkError:
        "Playback stopped because the connection to the laptop was interrupted.",
      iosFullscreenNote:
        "Opened iOS native fullscreen.",
    },
  };

  window.LocalFlixI18n = {
    lang: "en",
    t(key) {
      const dict = MESSAGES[this.lang] || MESSAGES.en;
      return dict[key] || MESSAGES.en[key] || key;
    },
  };
})();
