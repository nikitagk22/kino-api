export async function register() {
  // `next build` can import this module with the example env; runtime checks
  // must not make the build fail on placeholder values.
  if (process.env.NEXT_PHASE === "phase-production-build") return;
  const { checkRuntimeConfig } = await import("./lib/runtime-config");
  const { valid, issues } = checkRuntimeConfig();
  if (valid) return;
  const message = `Runtime configuration is invalid: ${issues.join("; ")}`;
  if (process.env.NODE_ENV === "production") throw new Error(message);
  console.warn(message);
}
