import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";

// Pure static SPA -> no @cloudflare/vite-plugin (nothing runs in workerd).
export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    sourcemap: false, // .map files in dist/ would be uploaded and served publicly
    chunkSizeWarningLimit: 700, // sigma+graphology chunk is ~470 kB min / ~117 kB gz, lazy-loaded
  },
});
