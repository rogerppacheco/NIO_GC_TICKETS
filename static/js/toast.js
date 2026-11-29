/**
 * Toast global NIO — disponível em todas as páginas via window.showToast.
 * Uso: showToast("Salvo com sucesso", "success")
 * Tipos: success | error | danger | info | warning
 */
(function (global) {
  "use strict";

  var DEFAULT_MS = 4000;
  var host = null;

  function ensureHost() {
    if (host && document.body.contains(host)) return host;
    host = document.getElementById("toast-container");
    if (!host) {
      host = document.createElement("div");
      host.id = "toast-container";
      host.setAttribute("aria-live", "polite");
      host.setAttribute("aria-relevant", "additions");
      document.body.appendChild(host);
    }
    return host;
  }

  function normalizeType(type) {
    var t = String(type || "info").toLowerCase();
    if (t === "ok" || t === "sucesso") return "success";
    if (t === "erro" || t === "danger") return "error";
    if (t === "warn") return "warning";
    if (t === "success" || t === "error" || t === "info" || t === "warning") return t;
    return "info";
  }

  function showToast(message, type, opts) {
    if (!message) return null;
    opts = opts || {};
    var duration = typeof opts.duration === "number" ? opts.duration : DEFAULT_MS;
    var container = ensureHost();
    var el = document.createElement("div");
    var kind = normalizeType(type);
    el.className = "toast toast-" + kind;
    el.setAttribute("role", kind === "error" ? "alert" : "status");

    var msg = document.createElement("span");
    msg.className = "toast-msg";
    msg.textContent = String(message);

    var close = document.createElement("button");
    close.type = "button";
    close.className = "toast-close";
    close.setAttribute("aria-label", "Fechar");
    close.textContent = "×";

    el.appendChild(msg);
    el.appendChild(close);
    container.appendChild(el);

    var closed = false;
    function dismiss() {
      if (closed) return;
      closed = true;
      el.classList.remove("is-in");
      el.classList.add("is-out");
      setTimeout(function () {
        if (el.parentNode) el.parentNode.removeChild(el);
      }, 280);
    }

    close.addEventListener("click", dismiss);
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        el.classList.add("is-in");
      });
    });
    if (duration > 0) setTimeout(dismiss, duration);
    return { el: el, dismiss: dismiss };
  }

  global.showToast = showToast;
})(typeof window !== "undefined" ? window : this);
