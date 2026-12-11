import { describe, expect, it } from "vitest";
import { buildTitleSearchQuery } from "../lib/title-search";

describe("title search query", () => {
  it("searches all title variants and filters by an optional exact year", () => {
    const result = buildTitleSearchQuery({ columns: "i.id", term: "Fight Club", rawYear: "1999", type: null, limit: 10 });

    expect(result).not.toBeNull();
    expect(result?.text).toContain("replace(lower(i.original_title), 'ё', 'е') LIKE lower($2) ESCAPE");
    expect(result?.text).toContain("AND i.year=$3");
    expect(result?.text).toContain("trim(regexp_replace(replace(lower(i.original_title), 'ё', 'е'), '[^[:alnum:]]+', ' ', 'g')) = $1");
    expect(result?.text).toContain("LIMIT $4 OFFSET $5");
    expect(result?.values).toEqual(["fight club", "Fight%Club%", 1999, 11, 0]);
  });

  it("keeps year optional", () => {
    const result = buildTitleSearchQuery({ columns: "i.id", term: "Fight Club", rawYear: null, type: null, limit: 10, offset: 24 });

    expect(result?.text).not.toContain("AND i.year=");
    expect(result?.text).toContain("LIMIT $3 OFFSET $4");
    expect(result?.values).toEqual(["fight club", "Fight%Club%", 11, 24]);
  });

  it.each(["", "not-a-year", "1869", "2201", "1999.5"])("rejects invalid year %s", (year) => {
    expect(buildTitleSearchQuery({ columns: "i.id", term: "Matrix", rawYear: year, type: null, limit: 24 })).toBeNull();
  });

  it("supports exact and type filters ignoring punctuation and special characters", () => {
    const result = buildTitleSearchQuery({ columns: "i.id", term: "The Matrix", rawYear: null, type: "movie", exact: true, limit: 8 });

    expect(result?.text).toContain("trim(regexp_replace(replace(lower(i.original_title), 'ё', 'е'), '[^[:alnum:]]+', ' ', 'g')) = $1");
    expect(result?.text).toContain("replace(lower(i.original_title), 'ё', 'е') LIKE lower($2) ESCAPE");
    expect(result?.text).toContain("AND i.media_type=$3");
    expect(result?.values).toEqual(["the matrix", "the%", "movie", 9, 0]);
  });

  it("treats punctuation and special characters as delimiters in prefix searches", () => {
    const resultWithDash = buildTitleSearchQuery({ columns: "i.id", term: "человек-паук", rawYear: null, type: null, limit: 8 });
    const resultWithSpace = buildTitleSearchQuery({ columns: "i.id", term: "человек паук", rawYear: null, type: null, limit: 8 });
    const resultWithColon = buildTitleSearchQuery({ columns: "i.id", term: "человек: паук!", rawYear: null, type: null, limit: 8 });

    expect(resultWithDash?.values[0]).toBe("человек паук");
    expect(resultWithSpace?.values[0]).toBe("человек паук");
    expect(resultWithColon?.values[0]).toBe("человек паук");

    expect(resultWithDash?.values[1]).toBe("человек%паук%");
    expect(resultWithSpace?.values[1]).toBe("человек%паук%");
    expect(resultWithColon?.values[1]).toBe("человек%паук%");
  });

  it("normalizes ё and е variants in both the query and database titles", () => {
    const resultWithYo = buildTitleSearchQuery({ columns: "i.id", term: "Тёмный", rawYear: null, type: null, limit: 8 });
    expect(resultWithYo?.values).toEqual(["темный", "Темный%", 9, 0]);
    expect(resultWithYo?.text).toContain("replace(lower(i.title_ru), 'ё', 'е') LIKE lower($2) ESCAPE");

    const resultWithYe = buildTitleSearchQuery({ columns: "i.id", term: "Темный", rawYear: null, type: null, limit: 8 });
    expect(resultWithYe?.values).toEqual(["темный", "Темный%", 9, 0]);
  });

  it("matches «Ёлки 12» and «Елки 12» with the same normalized query", () => {
    const withYo = buildTitleSearchQuery({ columns: "i.id", term: "Ёлки 12", rawYear: null, type: null, limit: 8 });
    const withYe = buildTitleSearchQuery({ columns: "i.id", term: "Елки 12", rawYear: null, type: null, limit: 8 });

    expect(withYo?.values).toEqual(["елки 12", "Елки%12%", 9, 0]);
    expect(withYe?.values).toEqual(withYo?.values);
    expect(withYo?.text).toContain("replace(lower(i.title_ru), 'ё', 'е') LIKE lower($2) ESCAPE");
  });

  it("matches item_title_aliases alongside all title variants", () => {
    const result = buildTitleSearchQuery({ columns: "i.id", term: "Ёлки 12", rawYear: null, type: null, limit: 8 });

    expect(result?.text).toContain("exact_aliases AS MATERIALIZED");
    expect(result?.text).toContain("candidates AS (");
    expect(result?.text).toContain("FROM item_title_aliases a");
    expect(result?.text).toContain("ON i.id=a.tmdb_id AND i.media_type=a.media_type");
    expect(result?.text).toContain("replace(lower(a.alias), 'ё', 'е') LIKE lower($2) ESCAPE");
  });

  it("supports thePrefix for English title aliases", () => {
    const result = buildTitleSearchQuery({ columns: "i.id", term: "Avengers", rawYear: null, type: null, limit: 8, thePrefix: true });
    expect(result?.values).toEqual(["avengers", "Avengers%", "the Avengers%", 9, 0]);
    expect(result?.text).toContain("replace(lower(i.original_title), 'ё', 'е') LIKE lower($3) ESCAPE");
    expect(result?.text).toContain("('the ' || $1)");
  });

  it("hides orphan negative rows in both search branches", () => {
    const result = buildTitleSearchQuery({ columns: "i.id", term: "Matrix", rawYear: null, type: null, limit: 8 });
    expect(result?.text.match(/i\.tmdb_status IN \('done', 'ignored'\)\s+AND \(i\.id > 0 OR i\.kp_id IS NOT NULL\)/g)).toHaveLength(2);
  });

  it("orders results by smart score taking popularity and votes into account", () => {
    const result = buildTitleSearchQuery({ columns: "i.id", term: "Avengers", rawYear: null, type: null, limit: 8 });
    expect(result?.text).toContain("LOG(GREATEST(COALESCE(i.votes_kp, 0) + COALESCE(i.votes_imdb, 0) + COALESCE(i.votes_tmdb, 0), 1)) * 5");
  });

  it("matches exact aliases once in a materialized CTE instead of per candidate", () => {
    const result = buildTitleSearchQuery({ columns: "i.id", term: "Matrix", rawYear: null, type: null, limit: 8 });
    const text = result?.text ?? "";
    const orderBy = text.slice(text.indexOf("ORDER BY"));

    expect(text).toContain("WITH exact_aliases AS MATERIALIZED");
    expect(text).toContain(
      "trim(regexp_replace(replace(lower(a.alias), 'ё', 'е'), '[^[:alnum:]]+', ' ', 'g')) = $1",
    );
    expect(text).toContain("LEFT JOIN exact_aliases ea ON ea.tmdb_id=i.id AND ea.media_type=i.media_type");
    expect(orderBy).toContain("ea.tmdb_id IS NOT NULL");
    expect(orderBy).not.toContain("FROM item_title_aliases");
    expect(orderBy).not.toContain("EXISTS (SELECT 1 FROM item_title_aliases");
  });

  it("keeps exact title matches ranked before non-exact matches", () => {
    const result = buildTitleSearchQuery({ columns: "i.id", term: "Matrix", rawYear: null, type: null, limit: 8 });
    const orderBy = result?.text.slice(result.text.indexOf("ORDER BY CASE WHEN ")) ?? "";

    expect(orderBy.indexOf("lower(i.title_ru)")).toBeGreaterThan(-1);
    expect(orderBy.indexOf("lower(i.title_en)")).toBeGreaterThan(orderBy.indexOf("lower(i.title_ru)"));
    expect(orderBy.indexOf("lower(i.original_title)")).toBeGreaterThan(orderBy.indexOf("lower(i.title_en)"));
    expect(orderBy.indexOf("ea.tmdb_id IS NOT NULL")).toBeGreaterThan(orderBy.indexOf("lower(i.original_title)"));
    expect(orderBy).toContain("THEN 0 ELSE 1 END");
  });

  it("keeps year, type and source filters in both candidate branches", () => {
    const result = buildTitleSearchQuery({ columns: "i.id", term: "Matrix", rawYear: "1999", type: "movie", limit: 8 });
    const text = result?.text ?? "";

    expect(text.match(/AND i\.year=\$3/g)).toHaveLength(2);
    expect(text.match(/AND i\.media_type=\$4/g)).toHaveLength(2);
    expect(text.match(/i\.tmdb_status IN \('done', 'ignored'\)/g)).toHaveLength(2);
    expect(result?.values).toEqual(["matrix", "Matrix%", 1999, "movie", 9, 0]);
  });

  it("keeps user input in bound parameters", () => {
    const term = "Matrix'; DROP TABLE titles; --";
    const result = buildTitleSearchQuery({ columns: "i.id", term, rawYear: null, type: null, limit: 8 });

    expect(result).not.toBeNull();
    expect(result?.text).not.toContain("DROP TABLE");
    expect(result?.text).toContain("LIKE lower($2)");
    expect(result?.values[1]).toContain("DROP");
    expect(result?.values[1]).toContain("TABLE");
    expect(result?.values).not.toContain(term);
  });
});
