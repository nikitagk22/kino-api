import { describe, expect, it } from "vitest";
import { creditsKey, groupCredits, type TitleCreditRow } from "../lib/credits";

function row(overrides: Partial<TitleCreditRow> = {}): TitleCreditRow {
  return {
    movie_id: 550,
    media_type: "movie",
    id: 819,
    name_ru: "Эдвард Нортон",
    name_en: "Edward Norton",
    profile_path: null,
    birth_date: null,
    profession: "actor",
    character_ru: null,
    character_en: "Narrator",
    order_index: 0,
    ...overrides,
  };
}

describe("batch credits", () => {
  it("groups rows by title and strips internal keys", () => {
    const grouped = groupCredits([
      row(),
      row({ id: 287, name_ru: "Брэд Питт", order_index: 1 }),
      row({ movie_id: 603, media_type: "movie", id: 638, name_ru: "Киану Ривз" }),
    ]);
    const fightClub = grouped.get(creditsKey(550, "movie"));
    expect(fightClub?.map((credit) => credit.id)).toEqual([819, 287]);
    expect(fightClub?.[0]).not.toHaveProperty("movie_id");
    expect(fightClub?.[0]).not.toHaveProperty("media_type");
    expect(grouped.get(creditsKey(603, "movie"))?.[0].name_ru).toBe("Киану Ривз");
  });

  it("keeps movie and tv entries with the same tmdb id separate", () => {
    const grouped = groupCredits([
      row({ media_type: "movie", id: 1 }),
      row({ media_type: "tv", id: 2 }),
    ]);
    expect(grouped.get(creditsKey(550, "movie"))).toHaveLength(1);
    expect(grouped.get(creditsKey(550, "tv"))).toHaveLength(1);
  });
});
