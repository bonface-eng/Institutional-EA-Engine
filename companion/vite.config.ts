import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "path";
import { fileURLToPath } from "node:url";

const configDir = path.dirname(fileURLToPath(import.meta.url));

export default defineConfig({
  envDir: path.resolve(configDir, ".."),
  plugins: [react()],
  resolve: {
    alias: {
      "@": path.resolve(configDir, "./src"),
      "@institutional-ea/cloud-contract": path.resolve(configDir, "../packages/cloud-contract/src/index.ts"),
    },
  },
  base: "./",
  server: {
    port: 5173,
    strictPort: true,
    watch: {
      ignored: ["**/release/**", "**/dist/**"],
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
