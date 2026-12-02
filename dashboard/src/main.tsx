import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { RouterProvider } from "react-router/dom";
import { initTheme } from "./app/theme.ts";
import "./index.css";
import { router } from "./router.tsx";

initTheme();

// After a deploy, an old tab may request a hashed chunk that no longer exists; with
// SPA fallback the server answers index.html (text/html). Reload once, guarded.
window.addEventListener("vite:preloadError", (event) => {
  const key = `preload-reload:${location.pathname}`;
  try {
    if (sessionStorage.getItem(key)) return; // already retried: let the error surface
    sessionStorage.setItem(key, "1");
  } catch {
    return; // no sessionStorage -> cannot guard against loops, so do not auto-reload
  }
  event.preventDefault();
  location.reload();
});

const rootEl = document.getElementById("root");
if (!rootEl) throw new Error("#root element missing from index.html");

createRoot(rootEl).render(
  <StrictMode>
    <RouterProvider router={router} />
  </StrictMode>,
);
