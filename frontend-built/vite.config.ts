import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "node:path";

export default defineConfig({
  plugins: [react()],
  base: "/built/",
  resolve: {
    alias: {
      "@ch2/ai-assistant": path.resolve(__dirname, "../shared/ai-assistant"),
      "@ch2/ai2-entry": path.resolve(__dirname, "../shared/ai2-entry"),
      "@ch2/ai2-screen": path.resolve(__dirname, "../shared/ai2-screen"),
      "@ch2/macro-shell": path.resolve(__dirname, "../shared/macro-shell"),
      "@ch2/region-picker": path.resolve(__dirname, "../shared/region-picker"),
      "@ch2/stats-glossary": path.resolve(__dirname, "../shared/stats-glossary"),
      "@ch2/analysis-help": path.resolve(__dirname, "../shared/analysis-help"),
      "@ch2/model-recommend": path.resolve(__dirname, "../shared/model-recommend"),
      clsx: path.resolve(__dirname, "node_modules/clsx"),
      axios: path.resolve(__dirname, "node_modules/axios"),
    },
  },
  server: {
    port: 5174,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
});
