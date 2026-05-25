(function () {
  if (window.__hobbesListenerInjected) return;
  window.__hobbesListenerInjected = true;

  const CONFIG = {
    scrollThrottle: 250,
    mouseMoveThrottle: 120,
    mouseMoveMinDelta: 8,
  };

  const startTime = Date.now();

  function getSelector(el) {
    const selector = {};

    const testId = el.getAttribute("data-testid");
    selector.dataTestId = testId || null;
    selector.id = el.id || null;
    selector.name = el.name || null;
    selector.cssSelector = getCssSelector(el);
    selector.xpath = getXPath(el);
    selector.tagName = el.tagName;
    selector.textContent = (el.textContent || "").trim().substring(0, 100);
    selector.className = el.className || null;

    return selector;
  }

  function getInteractionTarget(el) {
    if (!el || typeof el.closest !== "function") return el;

    const directMatch = el.closest(
      'button, [role="button"], [role="switch"], a, input, textarea, select, [data-testid]'
    );
    if (directMatch) return directMatch;

    const label = el.closest("label");
    if (label) {
      const control = label.querySelector(
        'input, button, [role="switch"], [role="button"], textarea, select'
      );
      if (control) return control;
      return label;
    }

    return el;
  }

  function getCssSelector(el) {
    if (el.id) return "#" + CSS.escape(el.id);
    const parts = [];
    let current = el;
    while (current && current !== document.body && current !== document.documentElement) {
      let part = current.tagName.toLowerCase();
      const parent = current.parentElement;
      if (parent) {
        const siblings = Array.from(parent.children).filter(
          (child) => child.tagName === current.tagName
        );
        if (siblings.length > 1) {
          part += ":nth-child(" + (Array.from(parent.children).indexOf(current) + 1) + ")";
        }
      }
      parts.unshift(part);
      current = current.parentElement;
    }
    return parts.join(" > ");
  }

  function getXPath(el) {
    if (el.id) return '//*[@id="' + el.id + '"]';
    const parts = [];
    let current = el;
    while (current && current.nodeType === Node.ELEMENT_NODE) {
      let index = 1;
      let sibling = current.previousSibling;
      while (sibling) {
        if (sibling.nodeType === Node.ELEMENT_NODE && sibling.tagName === current.tagName) {
          index++;
        }
        sibling = sibling.previousSibling;
      }
      parts.unshift(current.tagName.toLowerCase() + "[" + index + "]");
      current = current.parentNode;
    }
    return "/" + parts.join("/");
  }

  function captureEvent(event) {
    if (typeof window.__hobbesSendEvent !== "function") return;
    try {
      window.__hobbesSendEvent(JSON.stringify(event));
    } catch (_) {}
  }

  function getViewport() {
    return {
      width: window.innerWidth || document.documentElement.clientWidth || 0,
      height: window.innerHeight || document.documentElement.clientHeight || 0,
    };
  }

  function getCoordinates(e) {
    return {
      clientX: e.clientX,
      clientY: e.clientY,
      pageX: e.pageX,
      pageY: e.pageY,
    };
  }

  function getTargetRect(el) {
    if (!el || typeof el.getBoundingClientRect !== "function") return null;
    const rect = el.getBoundingClientRect();
    if (!rect || (rect.width === 0 && rect.height === 0)) return null;
    return {
      left: rect.left,
      top: rect.top,
      width: rect.width,
      height: rect.height,
    };
  }

  document.addEventListener(
    "click",
    function (e) {
      const target = getInteractionTarget(e.target);
      if (!target || !target.tagName) return;
      if (e.clientX >= document.documentElement.clientWidth) return;
      if (e.clientY >= document.documentElement.clientHeight) return;
      captureEvent({
        event_type: "click",
        event_data: {
          selector: getSelector(target),
          coordinates: getCoordinates(e),
          targetRect: getTargetRect(target),
          viewport: getViewport(),
        },
        page_url: window.location.href,
        ms_since_start: Date.now() - startTime,
      });
    },
    true
  );

  document.addEventListener(
    "change",
    function (e) {
      const target = e.target;
      if (!target || !target.tagName) return;
      if (!["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;
      captureEvent({
        event_type: "input",
        event_data: {
          selector: getSelector(target),
          value: target.value,
          inputType: target.type || null,
        },
        page_url: window.location.href,
        ms_since_start: Date.now() - startTime,
      });
    },
    true
  );

  let lastMouseMoveTime = 0;
  let lastMouseMovePosition = null;
  document.addEventListener(
    "mousemove",
    function (e) {
      const now = Date.now();
      if (now - lastMouseMoveTime < CONFIG.mouseMoveThrottle) return;

      const coordinates = getCoordinates(e);
      if (lastMouseMovePosition) {
        const deltaX = Math.abs(coordinates.clientX - lastMouseMovePosition.clientX);
        const deltaY = Math.abs(coordinates.clientY - lastMouseMovePosition.clientY);
        if (
          deltaX < CONFIG.mouseMoveMinDelta &&
          deltaY < CONFIG.mouseMoveMinDelta
        ) {
          return;
        }
      }

      lastMouseMoveTime = now;
      lastMouseMovePosition = coordinates;

      captureEvent({
        event_type: "mousemove",
        event_data: {
          coordinates: coordinates,
          viewport: getViewport(),
          buttons: e.buttons || 0,
        },
        page_url: window.location.href,
        ms_since_start: now - startTime,
      });
    },
    true
  );

  let lastScrollTime = 0;
  window.addEventListener(
    "scroll",
    function () {
      const now = Date.now();
      if (now - lastScrollTime < CONFIG.scrollThrottle) return;
      lastScrollTime = now;
      captureEvent({
        event_type: "scroll",
        event_data: {
          scrollX: window.scrollX || window.pageXOffset,
          scrollY: window.scrollY || window.pageYOffset,
        },
        page_url: window.location.href,
        ms_since_start: now - startTime,
      });
    },
    true
  );

  let currentUrl = window.location.href;

  function captureNavigation(newUrl, type) {
    if (newUrl === currentUrl) return;
    const previousUrl = currentUrl;
    currentUrl = newUrl;
    captureEvent({
      event_type: "navigation",
      event_data: {
        url: newUrl,
        previousUrl: previousUrl,
        navigationType: type,
      },
      page_url: newUrl,
      ms_since_start: Date.now() - startTime,
    });
  }

  const originalPushState = history.pushState;
  history.pushState = function () {
    originalPushState.apply(this, arguments);
    captureNavigation(window.location.href, "pushState");
  };

  const originalReplaceState = history.replaceState;
  history.replaceState = function () {
    originalReplaceState.apply(this, arguments);
    captureNavigation(window.location.href, "replaceState");
  };

  window.addEventListener("popstate", function () {
    captureNavigation(window.location.href, "popstate");
  });

  window.addEventListener("hashchange", function () {
    captureNavigation(window.location.href, "hashchange");
  });
})();
