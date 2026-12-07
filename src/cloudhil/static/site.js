document.querySelectorAll("[data-copy]").forEach(function (b) {
  b.onclick = function () {
    var pre = b.closest(".code").querySelector("pre");
    navigator.clipboard.writeText(pre.innerText).then(function () {
      b.textContent = b.getAttribute("data-done") || "Copied";
      setTimeout(function () {
        b.textContent = b.getAttribute("data-label") || "Copy";
      }, 1500);
    });
  };
});
document.querySelectorAll(".aud button").forEach(function (b) {
  b.onclick = function () {
    b.parentNode.querySelectorAll("button").forEach(function (x) {
      x.setAttribute("aria-pressed", x === b ? "true" : "false");
    });
    document.querySelectorAll("[data-aud]").forEach(function (p) {
      p.hidden = p.dataset.aud !== b.dataset.a;
    });
  };
});
(function () {
  // The server already wrote the real bench state in the HTML. This only
  // refreshes it; if the refresh fails, the server's text stays as it is.
  var el = document.getElementById("bench-pill");
  if (!el) return;
  fetch("/api/v1/status")
    .then(function (r) {
      if (!r.ok) throw new Error("status");
      return r.json();
    })
    .then(function (d) {
      var state = d.bench_state;
      var tpl = el.getAttribute("data-t-" + state);
      if (!tpl) return;
      el.textContent = tpl.replace("{n}", d.boards_ready).replace("{t}", d.boards_total);
      el.setAttribute("data-state", state);
      el.className = state === "online" ? "status ok" : state === "unknown" ? "status" : "status bad";
    })
    .catch(function () {});
})();
