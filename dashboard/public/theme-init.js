// Runs before first paint (classic script, allowed by CSP script-src 'self').
// Stamps <html data-theme="light|dark"> from the saved preference or the OS setting.
(function () {
  var pref = "system";
  try { pref = localStorage.getItem("pm:theme") || "system"; } catch { /* storage blocked */ }
  var dark = pref === "dark" || (pref !== "light" && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
  document.documentElement.setAttribute("data-theme-pref", pref);
})();
