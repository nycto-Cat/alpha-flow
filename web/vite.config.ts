import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

/** Hostnames allowed when accessing dev/preview via reverse proxy or custom DNS. */
const allowedHosts = [".alycat.cn", "alycat.cn", "localhost", "127.0.0.1"];

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 9101,
    strictPort: true,
    allowedHosts,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:9100",
        changeOrigin: true,
      },
      "/ws": {
        target: "ws://127.0.0.1:9100",
        ws: true,
        changeOrigin: true,
      },
    },
  },
  preview: {
    port: 9101,
    strictPort: true,
    allowedHosts,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:9100",
        changeOrigin: true,
      },
      "/ws": {
        target: "ws://127.0.0.1:9100",
        ws: true,
        changeOrigin: true,
      },
    },
  },
});
