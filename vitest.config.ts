import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    setupFiles: ["./tests/setup-env.ts"],
    exclude: ["temp/**", "node_modules/**", ".next/**"],
  },
});
