import { describe, expect, it } from "vitest";
import { countryFilterClause, createBoundedBooleanCache, minVotesClause, parseMinVotes } from "../lib/title-filters";

describe("minVotes filter", () => {
  it("leaves the filter disabled when the parameter is absent", () => {
    expect(parseMinVotes(null)).toBeUndefined();
  });

  it("accepts integers from 0 to 10 000 000", () => {
    expect(parseMinVotes("0")).toBe(0);
    expect(parseMinVotes(" 250 ")).toBe(250);
    expect(parseMinVotes("10000000")).toBe(10_000_000);
  });

  it.each(["", " ", "-1", "1.5", "1e3", "abc", "10000001", "+5"])(
    "rejects invalid minVotes value %j",
    (value) => {
      expect(parseMinVotes(value)).toBeNull();
    },
  );

  it("filters on the highest vote count across rating sources", () => {
    expect(minVotesClause("$4")).toBe(
      "GREATEST(COALESCE(i.votes_tmdb,0), COALESCE(i.votes_imdb,0), COALESCE(i.votes_kp,0)) >= $4",
    );
  });

  it("uses the selected source's votes when sorting by a provider", () => {
    expect(minVotesClause("$4", "kinopoisk")).toBe("COALESCE(i.votes_kp,0) >= $4");
    expect(minVotesClause("$4", "imdb")).toBe("COALESCE(i.votes_imdb,0) >= $4");
    expect(minVotesClause("$4", "tmdb")).toBe("COALESCE(i.votes_tmdb,0) >= $4");
  });
});

describe("country filter clause", () => {
  it("matches legacy country names when no code is known", () => {
    expect(countryFilterClause("$2", null)).toBe(
      "string_to_array(replace(i.countries_ru, ', ', ','), ',') && $2::text[]",
    );
  });

  it("treats a non-empty country_codes array as authoritative", () => {
    const clause = countryFilterClause("$2", "$3");

    expect(clause).toBe(
      "((i.country_codes IS NOT NULL AND cardinality(i.country_codes) > 0 AND i.country_codes @> ARRAY[$3::text])"
      + " OR ((i.country_codes IS NULL OR cardinality(i.country_codes) = 0) AND string_to_array(replace(i.countries_ru, ', ', ','), ',') && $2::text[]))",
    );
    expect(clause.indexOf("i.country_codes @>")).toBeLessThan(clause.indexOf("i.countries_ru"));
  });
});

describe("bounded boolean cache", () => {
  it("evicts the least recently used entries and stays bounded", () => {
    const cache = createBoundedBooleanCache(3);
    cache.set("a", true);
    cache.set("b", false);
    cache.set("c", true);
    expect(cache.get("a")).toBe(true);
    cache.set("d", true);
    expect(cache.size).toBe(3);
    expect(cache.get("b")).toBeUndefined();
    expect(cache.get("a")).toBe(true);
    expect(cache.get("c")).toBe(true);
    expect(cache.get("d")).toBe(true);
    for (let index = 0; index < 100; index += 1) cache.set(`k${index}`, index % 2 === 0);
    expect(cache.size).toBe(3);
  });
});
