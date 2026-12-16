import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  base: "/plan-inspector-assets/",
  build: {
    outDir: fileURLToPath(new URL("../web/plan-inspector-build", import.meta.url)),
    emptyOutDir: true,
    manifest: true,
    sourcemap: false,
    target: "es2022",
    rolldownOptions: {
      input: "src/main.tsx",
      output: {
        entryFileNames: "assets/plan-inspector-[hash].js",
        chunkFileNames: "assets/plan-inspector-[hash].js",
        assetFileNames: "assets/plan-inspector-[hash][extname]"
      }
    }
  },
  test: {
    environment: "jsdom",
    include: ["tests/**/*.test.ts", "tests/**/*.test.tsx"],
    restoreMocks: true,
    clearMocks: true,
    testTimeout: 10000,
    maxWorkers: 1
  }
});
