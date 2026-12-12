import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 开发时：vite 5173 把 /api 代理到 FastAPI 8000
// 交付时：pnpm build 产物由 FastAPI 直接托管，单进程
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
