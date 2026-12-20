(function () {
  "use strict";

  var statusEl = document.getElementById("status");
  var currentState = statusEl ? statusEl.getAttribute("data-state") : null;

  function updatePill(state) {
    var pill = document.getElementById("state-pill");
    if (!pill || !state) return;
    pill.textContent = String(state).toUpperCase();
    pill.className = "pill state-pill state-" + state;
    if (statusEl) {
      statusEl.className = statusEl.className.replace(/\bstate-[a-z]+\b/g, "state-" + state);
      statusEl.setAttribute("data-state", state);
    }
  }

  async function poll() {
    if (document.hidden) return;
    try {
      var response = await fetch("/api/overview", {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
        cache: "no-store"
      });
      if (!response.ok) return;
      var payload = await response.json();
      var nextState = payload && payload.state ? payload.state.state : null;
      if (!nextState) return;
      if (currentState && nextState !== currentState) {
        window.location.reload();
        return;
      }
      updatePill(nextState);
      currentState = nextState;
    } catch (err) {
      /* dashboard stays usable if one poll fails */
    }
  }

  if (statusEl) {
    window.setInterval(poll, 8000);
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) poll();
    });
  }

  var dialog = document.getElementById("force-exit-dialog");
  var tradeIdInput = document.getElementById("force-exit-tradeid");
  var targetText = document.getElementById("force-exit-target");

  document.querySelectorAll(".js-force-exit").forEach(function (button) {
    button.addEventListener("click", function () {
      if (!dialog || !tradeIdInput) return;
      var tradeId = button.getAttribute("data-trade-id") || "";
      var pair = button.getAttribute("data-pair") || "unknown pair";
      tradeIdInput.value = tradeId;
      if (targetText) {
        targetText.textContent = "Trade #" + tradeId + " · " + pair;
      }
      var form = dialog.querySelector("form");
      if (form) {
        form.reset();
        if (tradeIdInput) tradeIdInput.value = tradeId;
      }
      if (typeof dialog.showModal === "function") {
        dialog.showModal();
      } else {
        dialog.setAttribute("open", "");
      }
    });
  });

  document.querySelectorAll("[data-close-dialog]").forEach(function (button) {
    button.addEventListener("click", function () {
      if (!dialog) return;
      if (typeof dialog.close === "function") dialog.close();
      else dialog.removeAttribute("open");
    });
  });

  if (dialog) {
    dialog.addEventListener("click", function (event) {
      if (event.target === dialog && typeof dialog.close === "function") {
        dialog.close();
      }
    });
  }

  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function () {
      var submitButton = form.querySelector("button[type=submit]");
      if (submitButton) {
        window.setTimeout(function () { submitButton.disabled = true; }, 0);
      }
    });
  });
})();
