import type { MediaType } from "./types";

export interface TitleCreditRow {
  movie_id: number;
  media_type: MediaType;
  id: number;
  name_ru: string | null;
  name_en: string | null;
  profile_path: string | null;
  birth_date: string | null;
  profession: string;
  character_ru: string | null;
  character_en: string | null;
  order_index: number | null;
  source?: "tmdb" | "kinopoisk";
  kinopoiskId?: number | null;
}

export type TitleCredit = Omit<TitleCreditRow, "movie_id" | "media_type">;

export function creditsKey(tmdbId: number, type: MediaType) {
  return `${tmdbId}:${type}`;
}

/** Group one batched credits query by title without leaking internal keys. */
export function groupCredits(rows: TitleCreditRow[]): Map<string, TitleCredit[]> {
  const grouped = new Map<string, TitleCredit[]>();
  for (const row of rows) {
    const { movie_id, media_type, ...credit } = row;
    const key = creditsKey(movie_id, media_type);
    const list = grouped.get(key);
    if (list) list.push(credit);
    else grouped.set(key, [credit]);
  }
  return grouped;
}
