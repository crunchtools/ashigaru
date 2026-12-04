(function () {
  "use strict";
  // Chrome offers to install the Desk only with a service worker (sw.js); every page registers it.
  var sw = document.currentScript && document.currentScript.dataset.sw;
  if (sw && "serviceWorker" in navigator) {
    navigator.serviceWorker.register(sw, { scope: "/ui" }).catch(function (err) { console.warn("desk: no service worker", err); });
  }
  var main = document.getElementById("live");
  var fresh = document.getElementById("fresh");
  if (!main || !fresh) return;
  var dot = document.querySelector(".dot");
  var busy = false;

  // Scott midway through a form: an open confirmation, a typed note, a lane or seat picked. The swap
  // would throw it away, so the poll waits until he submits or cancels.
  function touched() {
    if (main.querySelector("details[open]")) return true;
    var fields = main.querySelectorAll("textarea, select");
    for (var i = 0; i < fields.length; i++) {
      var f = fields[i];
      if (f.tagName === "TEXTAREA" ? f.value !== f.defaultValue : !f.options[f.selectedIndex].defaultSelected) return true;
    }
    return false;
  }

  function poll() {
    if (document.hidden || busy || touched()) return;
    busy = true;
    fetch(main.dataset.fragment, { credentials: "same-origin", headers: { "Accept": "text/html" } })
      .then(function (r) {
        if (r.status === 401 || r.status === 403) { location.reload(); return null; }
        if (r.status !== 200) throw new Error("status " + r.status);
        var stamp = r.headers.get("X-Desk-Updated");
        return r.text().then(function (html) { return { html: html, stamp: stamp }; });
      })
      .then(function (res) {
        if (!res) return;
        var parsed = new DOMParser().parseFromString(res.html, "text/html");
        main.replaceChildren.apply(main, Array.prototype.slice.call(parsed.body.childNodes));
        if (res.stamp) fresh.dataset.updated = res.stamp;
        if (dot) dot.classList.remove("stale");
        localize();
        bottom();
        tick();
      })
      .catch(function (err) {
        if (dot) dot.classList.add("stale");
        console.warn("desk: poll failed", err);
      })
      .then(function () { busy = false; });
  }

  // The server writes each time in UTC; the viewer's own browser knows their zone, so it rewrites
  // every <time datetime> as local "MM-DD HH:MM TZ".
  var zone = new Intl.DateTimeFormat(undefined, { timeZoneName: "short" });
  function localize() {
    var times = main.querySelectorAll("time[datetime]");
    for (var i = 0; i < times.length; i++) {
      var d = new Date(times[i].getAttribute("datetime"));
      if (isNaN(d)) continue;
      var name = (zone.formatToParts(d).filter(function (p) { return p.type === "timeZoneName"; })[0] || {}).value || "";
      var pad = function (n) { return (n < 10 ? "0" : "") + n; };
      times[i].textContent = pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + (name ? " " + name : "");
      times[i].title = times[i].getAttribute("datetime");
    }
  }

  // A pane reads from its foot, where the seat's prompt is.
  function bottom() {
    var pane = main.querySelector("pre.pane");
    if (pane) pane.scrollTop = pane.scrollHeight;
  }

  function tick() {
    var t = Date.parse(fresh.dataset.updated);
    if (isNaN(t)) { fresh.textContent = "Live"; return; }
    var s = Math.max(0, Math.round((Date.now() - t) / 1000));
    if (dot) dot.classList.toggle("stale", s > 60);
    fresh.textContent = "Live · updated " + (s > 90 ? Math.round(s / 60) + " min" : s + " s") + " ago";
  }

  main.addEventListener("click", function (e) {
    var close = e.target.closest("[data-close]");
    var open = close && close.closest("details");
    if (open) open.open = false;
  });

  // A phone freezes a background tab, so the page could come back showing data from hours ago
  // behind a green dot. Read again the moment it is visible.
  document.addEventListener("visibilitychange", function () { if (!document.hidden) poll(); });
  window.addEventListener("pageshow", function (e) { if (e.persisted) poll(); });
  localize();
  bottom();
  // A page may ask for a faster poll (data-every, ms): the seat page shows a live pane.
  setInterval(poll, Number(main.dataset.every) || 15000);
  setInterval(tick, 1000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) poll(); });
  tick();
})();
