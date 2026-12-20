import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { buildDirectBatchQuery, directBatchId, isDirectBatchSource } from "../lib/title-batch";

describe("batch title direct resolver", () => {
  it("returns no query for an empty batch", () => {
    expect(buildDirectBatchQuery([])).toBeNull();
  });

  it("builds one branch for one source and casts numeric ids", () => {
    const query = buildDirectBatchQuery([{ index: 0, source: "tmdb", rawId: "550", type: "movie" }]);
    expect(query).not.toBeNull();
    expect(query!.text).toContain("titles");
    expect(query!.text).toContain("i.id = inp.raw_id::bigint");
    expect(query!.text).toContain("i.media_type = inp.media_type");
    expect(query!.text).toContain("inp.source = 'tmdb'");
    expect(query!.text).toContain("i.tmdb_status IN ('done', 'ignored')");
    expect(query!.text).not.toContain("mapping_status");
    expect(query!.text).toContain("SELECT DISTINCT ON (idx)");
    expect(query!.values).toEqual([0, "tmdb", "550", "movie"]);
  });

  it("keeps IMDb ids textual and adds a branch per source", () => {
    const query = buildDirectBatchQuery([
      { index: 0, source: "imdb", rawId: "tt0137523", type: null },
      { index: 1, source: "kinopoisk", rawId: "361", type: null },
      { index: 2, source: "shikimori", rawId: "20", type: "tv" },
    ]);
    expect(query).not.toBeNull();
    expect(query!.text.match(/UNION ALL/g)).toHaveLength(2);
    expect(query!.text).toContain("i.imdb_id = inp.raw_id");
    expect(query!.text).not.toContain("i.imdb_id = inp.raw_id::bigint");
    expect(query!.text).toContain("i.kp_id = inp.raw_id::bigint");
    expect(query!.text).toContain("i.shikimori_id = inp.raw_id::bigint");
    expect(query!.values).toEqual([
      0, "imdb", "tt0137523", null,
      1, "kinopoisk", "361", null,
      2, "shikimori", "20", "tv",
    ]);
  });

  it("validates direct identifiers without changing them", () => {
    expect(directBatchId("tmdb", " 550 ")).toBe("550");
    expect(directBatchId("kinopoisk", "kp_361")).toBe("361");
    expect(directBatchId("imdb", " TT0137523 ")).toBe("tt0137523");
    expect(directBatchId("imdb", "tt0137523x")).toBeNull();
    expect(directBatchId("tmdb", "abc")).toBeNull();
    expect(isDirectBatchSource("tmdb")).toBe(true);
    expect(isDirectBatchSource("tvdb")).toBe(true);
    expect(isDirectBatchSource("tvmaze")).toBe(true);
    expect(isDirectBatchSource("constructor")).toBe(false);
    expect(isDirectBatchSource("__proto__")).toBe(false);
    expect(isDirectBatchSource("toString")).toBe(false);
    expect(directBatchId("tvdb", "2344")).toBe("2344");
    expect(directBatchId("tvmaze", " 123 ")).toBe("123");

    const tvmaze = buildDirectBatchQuery([
      { index: 0, source: "tvmaze", rawId: "44716", type: null },
    ]);
    expect(tvmaze!.text).toContain("i.media_type = 'tv'");
    expect(tvmaze!.text).toContain("i.tvmaze_id = inp.raw_id::bigint");

    const kinopoisk = buildDirectBatchQuery([
      { index: 0, source: "kinopoisk", rawId: "361", type: null },
    ]);
    expect(kinopoisk!.text).toContain("i.kp_id = inp.raw_id::bigint");
    expect(kinopoisk!.text).toContain("(i.mapping_status IS NULL OR i.mapping_status = 'verified')");
  });
});


describe("prepared statement helper", () => {
  it("uses the pg named-query form", () => {
    const source = readFileSync(new URL("../lib/db.ts", import.meta.url), "utf8");
    expect(source).toContain("export async function queryPrepared");
    expect(source).toContain("getPool().query<T>({ name, text, values })");
  });
});
