(function () {
  "use strict";
  const body = document.body;
  const target = (body && body.dataset && body.dataset.target) || "/";
  window.location.replace(target);
})();
