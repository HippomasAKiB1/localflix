(function () {
  "use strict";
  const form = document.getElementById("tokenForm");
  const input = document.getElementById("tokenInput");
  if (!form || !input) return;

  form.addEventListener("submit", () => {
    const raw = input.value.trim();
    if (!raw) return;
    try {
      if (raw.includes("://") || raw.includes("?t=") || raw.includes("&t=")) {
        const parsed = new URL(raw, window.location.origin);
        const tok = parsed.searchParams.get("t") || parsed.searchParams.get("token");
        if (tok) {
          input.value = tok;
        }
      }
    } catch (_err) {
      // Keep raw token if URL parsing fails
    }
  });
})();
