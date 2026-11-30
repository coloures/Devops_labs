import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vitest/config";

// base нужен для GitHub Pages project site: например VITE_BASE=/devops_proj/.
export default defineConfig({
  base: process.env.VITE_BASE || "/",
  plugins: [vue()],
  test: {
    environment: "node",
    include: ["src/**/*.test.ts"],
  },
});
