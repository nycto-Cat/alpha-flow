import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

/** API proxy target — keep in sync with ALPHAFLOW_PORT (.env). */
const API_TARGET = process.env.VITE_API_PROXY_TARGET ?? "http://127.0.0.1:9100";
/** Long-running research endpoints (e.g. POST /api/predictions/run). */
const PROXY_TIMEOUT_MS = 10 * 60 * 1000;

const apiProxy = {
  target: API_TARGET,
  changeOrigin: true,
  timeout: PROXY_TIMEOUT_MS,
  proxyTimeout: PROXY_TIMEOUT_MS,
};

const wsProxy = {
  target: API_TARGET.replace(/^http/, "ws"),
  ws: true,
  changeOrigin: true,
  timeout: PROXY_TIMEOUT_MS,
  proxyTimeout: PROXY_TIMEOUT_MS,
};

/** Hostnames allowed when accessing dev/preview via reverse proxy or custom DNS. */
const allowedHosts = [".alycat.cn", "alycat.cn", "localhost", "192.168.3.14"];

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 9101,
    strictPort: true,
    allowedHosts,
    proxy: {
      "/api": apiProxy,
      "/ws": wsProxy,
    },
  },
  preview: {
    port: 9101,
    strictPort: true,
    allowedHosts,
    proxy: {
      "/api": apiProxy,
      "/ws": wsProxy,
    },
  },
});
