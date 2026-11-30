(function () {
  "use strict";
  var main = document.getElementById("live");
  var fresh = document.getElementById("fresh");
  if (!main || !fresh) return;
  var dot = document.querySelector(".dot");
  var busy = false;

  function poll() {
    if (document.hidden || busy) return;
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
        tick();
      })
      .catch(function (err) {
        if (dot) dot.classList.add("stale");
        console.warn("desk: poll failed", err);
      })
      .then(function () { busy = false; });
  }

  function tick() {
    var t = Date.parse(fresh.dataset.updated);
    if (isNaN(t)) { fresh.textContent = "Live"; return; }
    var s = Math.max(0, Math.round((Date.now() - t) / 1000));
    fresh.textContent = "Live · updated " + (s > 90 ? Math.round(s / 60) + " min" : s + " s") + " ago";
  }

  setInterval(poll, 15000);
  setInterval(tick, 1000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) poll(); });
  tick();
})();
