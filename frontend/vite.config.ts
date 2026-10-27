/// <reference types="vitest" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In dev the browser talks to this server, which forwards the API paths to the gateway, so
// no CORS setup is needed locally. A deployed build calls VITE_API_BASE directly (see api.ts).
const GATEWAY = process.env.GATEWAY_URL ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/demo": GATEWAY,
      "/health": GATEWAY,
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test-setup.ts"],
  },
});
