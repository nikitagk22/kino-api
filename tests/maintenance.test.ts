import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const source = readFileSync(new URL("../scripts/maintenance.mjs", import.meta.url), "utf8");

describe("database maintenance", () => {
  it("resets stale OMDb rate_limited rows", () => {
    expect(source).toContain("resetOmdbRateLimited");
    expect(source).toContain("SET omdb_status = NULL, updated_at = NOW()");
    expect(source).toContain("WHERE omdb_status = 'rate_limited'");
    expect(source).toContain("INTERVAL '24 hours'");
    expect(source).toContain("omdb_rate_limited_reset");
    expect(source).toContain("await resetOmdbRateLimited(client);");
  });
});
