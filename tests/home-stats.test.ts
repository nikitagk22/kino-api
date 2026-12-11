import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const source = readFileSync(new URL("../app/page.tsx", import.meta.url), "utf8");

describe("home catalog stats", () => {
  it("reads the shared catalog_stats row instead of counting tables", () => {
    expect(source).toContain("SELECT movies, shows, episodes, people FROM catalog_stats WHERE id");
    expect(source).not.toContain("memoizeAsync");
    expect(source).not.toContain("count(*) FILTER (WHERE media_type='movie'");
  });
});
