import vue from "@vitejs/plugin-vue";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

// base нужен для GitHub Pages project site (например VITE_BASE=/Devops_labs/).
// Берём из переменной окружения ИЛИ из .env.local (через loadEnv), иначе "/".
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  return {
    base: process.env.VITE_BASE || env.VITE_BASE || "/",
    plugins: [vue()],
    test: {
      environment: "node",
      include: ["src/**/*.test.ts"],
    },
  };
});
