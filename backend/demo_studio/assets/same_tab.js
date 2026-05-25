(function () {
  if (window.__hobbesSameTabActive) return;
  window.__hobbesSameTabActive = true;

  const originalOpen = window.open;
  window.open = function (url) {
    if (url && typeof url === "string" && url !== "about:blank") {
      window.location.href = url;
      return window;
    }
    return originalOpen.apply(this, arguments);
  };

  document.addEventListener(
    "click",
    function (e) {
      let el = e.target;
      while (el && el.tagName !== "A") {
        el = el.parentElement;
      }
      if (!el || el.tagName !== "A") return;

      const target = el.getAttribute("target");
      if (target === "_blank" || target === "_new") {
        const href = el.href;
        if (href && !href.startsWith("javascript:")) {
          e.preventDefault();
          window.location.href = href;
        }
      }
    },
    true
  );
})();
