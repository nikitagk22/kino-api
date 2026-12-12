export async function register() {
  // `next build` can import this module with the example env; runtime checks
  // must not make the build fail on placeholder values.
  if (process.env.NEXT_PHASE === "phase-production-build") return;
  // `instrumentation` runs for both Node and Edge runtimes.  The config loader
  // uses node:fs, so only the Node runtime may load it.
  if (process.env.NEXT_RUNTIME === "edge") return;

  const { startKinoConfigWatcher } = await import("./lib/kino-config");
  startKinoConfigWatcher();

  const { checkRuntimeConfig } = await import("./lib/runtime-config");
  const { valid, issues } = checkRuntimeConfig();
  if (valid) return;
  const message = `Runtime configuration is invalid: ${issues.join("; ")}`;
  if (process.env.NODE_ENV === "production") throw new Error(message);
  console.warn(message);
}
