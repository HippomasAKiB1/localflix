(function () {
  "use strict";

  const MESSAGES = {
    en: {
      emptyTitle: "No videos found",
      emptySearch: "No videos match your search.",
      emptyFolder: "This folder has no supported video files.",
      codecUnsupported:
        "Your browser could not play this file's video or audio codec directly. MP4 (H.264 + AAC) plays most reliably across phones.",
      networkError:
        "Playback stopped because the connection to the laptop was interrupted.",
      iosFullscreenNote:
        "Opened iOS native fullscreen. Custom web overlays are hidden by Safari during native fullscreen.",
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
