"use strict";

(() => {
  const root = document.documentElement;
  const storageKey = "sentinel-theme";
  root.dataset.theme = "dark";
  try {
    const saved = localStorage.getItem(storageKey);
    if (saved === "light" || saved === "dark") root.dataset.theme = saved;
  } catch {
    // The toggle still works for this page when storage is unavailable.
  }

  document.addEventListener("DOMContentLoaded", () => {
    const button = document.getElementById("theme-toggle");
    const updateButton = () => {
      button.setAttribute("aria-pressed", String(root.dataset.theme === "dark"));
    };

    updateButton();
    button.hidden = false;
    button.addEventListener("click", () => {
      root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
      updateButton();
      try {
        localStorage.setItem(storageKey, root.dataset.theme);
      } catch {
        // Keep the selected theme for the current page.
      }
    });
  }, {once: true});
})();
