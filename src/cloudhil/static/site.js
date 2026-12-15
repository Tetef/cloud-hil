document.querySelectorAll("[data-copy]").forEach(function (b) {
  b.onclick = function () {
    var box = b.closest(".code");
    var all = box.querySelectorAll("pre");
    var pre = all[+box.getAttribute("data-i") || 0] || all[0]; // the prompt on screen
    navigator.clipboard.writeText(pre.innerText).then(function () {
      b.textContent = b.getAttribute("data-done") || "Copied";
      setTimeout(function () {
        b.textContent = b.getAttribute("data-label") || "Copy";
      }, 1500);
    });
  };
});
document.querySelectorAll("[data-slides]").forEach(function (box) {
  // Prompts to swipe through. Scrolling is native (finger, trackpad, keyboard);
  // this only keeps the counter and the dots in step, and drives the arrows.
  var track = box.querySelector(".track");
  var slides = track.querySelectorAll("pre");
  var dots = box.querySelectorAll(".dots i");
  var pos = box.querySelector("[data-pos]");
  function index() {
    var w = track.clientWidth || 1;
    return Math.max(0, Math.min(slides.length - 1, Math.round(track.scrollLeft / w)));
  }
  function show() {
    var i = index();
    box.setAttribute("data-i", i);
    if (pos) pos.textContent = i + 1;
    dots.forEach(function (d, n) {
      d.className = n === i ? "on" : "";
    });
  }
  function go(step) {
    var i = (index() + step + slides.length) % slides.length;
    var calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    track.scrollTo({ left: i * track.clientWidth, behavior: calm ? "auto" : "smooth" });
  }
  track.addEventListener("scroll", show, { passive: true });
  box.querySelector("[data-prev]").onclick = function () {
    go(-1);
  };
  box.querySelector("[data-next]").onclick = function () {
    go(1);
  };
  show();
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
      // The state shown on each board card comes from the same answer.
      var sec = document.getElementById("benches");
      if (!sec || !d.boards) return;
      d.boards.forEach(function (b) {
        var card = document.querySelector('[data-board="' + b.id + '"] .board-state');
        var label = sec.getAttribute("data-t-" + String(b.state).replace("_", "-"));
        if (!card || !label) return;
        card.textContent = label;
        card.setAttribute("data-state", b.state);
      });
    })
    .catch(function () {});
})();
