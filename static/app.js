/* Зөвхөн нэмэлт тав тух: загвар солих, үсэг тоолох, илгээхийн өмнөх шалгалт. JS-гүй ч бүх урсгал ажиллана.
   <head>-д defer-гүй ачаална — загвар нь хуудас зурагдахаас өмнө тогтож, анивчихгүй. */
(function () {
  "use strict";
  var root = document.documentElement, KEY = "prayer.theme";

  function saved() { try { return localStorage.getItem(KEY); } catch (e) { return null; } }
  root.classList.add("js");
  root.dataset.theme = saved() === "light" ? "light" : "dark";

  function initTheme() {
    var btn = document.getElementById("theme");
    if (!btn) return;
    function label() {
      btn.setAttribute("aria-label", root.dataset.theme === "dark" ? "Цайвар горимд шилжих" : "Бараан горимд шилжих");
    }
    label();
    btn.addEventListener("click", function () {
      root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
      try { localStorage.setItem(KEY, root.dataset.theme); } catch (e) { /* хадгалах боломжгүй ч ажиллана */ }
      label();
    });
  }

  function initCounter() {
    var out = document.querySelector("[data-count-for]");
    var el = out && document.getElementById(out.dataset.countFor);
    if (!el) return;
    function update() { out.textContent = el.value.length + " / " + el.maxLength; }
    el.addEventListener("input", update);
    update();
    out.hidden = false;
  }

  /* Мессежүүд нь template-ийн data-* дотор байна */
  function problem(el, form) {
    var d = el.dataset, v = el.value;
    if (el.type === "radio") return form.querySelector('[name="' + el.name + '"]:checked') ? "" : d.required;
    if (el.type !== "password") v = v.trim();
    if (d.required && !v) return d.required;
    if (d.short && v.length < Number(d.min)) return d.short;
    if (d.match && v !== document.getElementById(d.match).value) return d.mismatch;
    return "";
  }

  function show(el, msg) {
    var box = document.getElementById(el.name + "-err");
    if (!box) return;
    box.textContent = msg;
    box.hidden = !msg;
    if (el.type === "radio") return;
    if (msg) el.setAttribute("aria-invalid", "true"); else el.removeAttribute("aria-invalid");
  }

  function initForms() {
    document.querySelectorAll("form[data-check]").forEach(function (form) {
      var fields = Array.prototype.slice.call(form.querySelectorAll("[data-required]"));
      /* Засмагц мессежийг арилгана (radio бүлгийн аль ч товчноос) */
      form.addEventListener("input", function (ev) {
        fields.forEach(function (el) {
          if (el.name !== ev.target.name) return;
          var box = document.getElementById(el.name + "-err");
          if (box && !box.hidden && !problem(el, form)) show(el, "");
        });
      });
      form.addEventListener("submit", function (ev) {
        var first = null;
        fields.forEach(function (el) {
          var msg = problem(el, form);
          show(el, msg);
          if (msg && !first) first = el;
        });
        if (first) { ev.preventDefault(); first.focus(); }
      });
    });

    /* Хоёр дарж давхар илгээхээс сэргийлнэ. Товчны name/value илгээгдсэний дараа л идэвхгүй болгоно. */
    document.addEventListener("submit", function (ev) {
      if (ev.defaultPrevented) return;
      var btn = ev.submitter;
      setTimeout(function () {
        if (!btn) return;
        if (btn.dataset.busy) { btn.dataset.idle = btn.textContent; btn.textContent = btn.dataset.busy; }
        btn.disabled = true;
      }, 0);
    });
    window.addEventListener("pageshow", function (ev) {
      if (!ev.persisted) return;
      document.querySelectorAll("button:disabled").forEach(function (btn) {
        btn.disabled = false;
        if (btn.dataset.idle) btn.textContent = btn.dataset.idle;
      });
    });
  }

  /* Ишлэлийг 6 секунд тутам солино. Дээр нь хулгана байх, эсвэл таб нуугдсан үед түр зогсоно. */
  function initVerses() {
    document.querySelectorAll("[data-verses]").forEach(function (box) {
      var items = box.querySelectorAll(".v"), i = 0;
      if (items.length < 2) return;
      setInterval(function () {
        if (document.hidden || box.matches(":hover")) return;
        items[i].classList.remove("on");
        i = (i + 1) % items.length;
        items[i].classList.add("on");
      }, 6000);
    });
  }

  document.addEventListener("DOMContentLoaded", function () { initTheme(); initCounter(); initForms(); initVerses(); });
})();
