// Runs in the page itself, before the page's own scripts: remembers the actions the
// page gives the browser's media keys (navigator.mediaSession), so the bridge can
// press «next» and «previous» as Chrome's own media controls do, but in this tab,
// not in whichever tab Chrome's one media session points at.
(() => {
  if (typeof window.__astraMediaAction === "function") return;
  const proto = window.MediaSession && window.MediaSession.prototype;
  if (!proto || typeof proto.setActionHandler !== "function") return;
  const handlers = new Map();
  const original = proto.setActionHandler;
  proto.setActionHandler = function (action, handler) {
    if (typeof handler === "function") handlers.set(action, handler);
    else handlers.delete(action);
    return original.call(this, action, handler);
  };
  Object.defineProperty(window, "__astraMediaAction", {
    value: (action) => {
      const handler = handlers.get(action);
      if (!handler) return false;
      handler({ action });
      return true;
    },
  });
})();
