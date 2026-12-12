import { hasCyrillic } from "./localization";
import type { TitleCredit } from "./credits";
import type { MediaType, TitleRow } from "./types";

export interface KpFact {
  text: string;
  type: string;
  spoiler: boolean;
}

export interface KpAwardPerson {
  kinopoiskId: number;
  nameRu: string | null;
  nameEn: string | null;
  posterUrl: string | null;
  webUrl: string | null;
}

export interface KpAward {
  name: string | null;
  nominationName: string | null;
  year: number | null;
  win: boolean;
  imageUrl: string | null;
  persons: KpAwardPerson[];
}

export interface KpBoxOffice {
  type: string;
  amount: number;
  currencyCode: string | null;
  name: string | null;
  symbol: string | null;
  source?: "kinopoisk" | "tmdb";
}

export interface KpDistribution {
  type: string | null;
  subType: string | null;
  date: string | null;
  reRelease: boolean;
  country: string | null;
  companies: Array<{ name: string }>;
}

export interface KpRelation {
  kinopoiskId: number;
  nameRu: string | null;
  nameEn: string | null;
  nameOriginal: string | null;
  posterUrl: string | null;
  posterUrlPreview: string | null;
  relationType: string;
  tmdbId?: number | null;
  imdbId?: string | null;
}

export interface KpVideo {
  url: string;
  name: string | null;
  site: string | null;
}

export interface KpStaff {
  staffId: number | null;
  tmdbId?: number | null;
  source?: "kinopoisk" | "tmdb";
  nameRu: string | null;
  nameEn: string | null;
  description: string | null;
  posterUrl: string | null;
  professionText: string | null;
  professionKey: string | null;
}

export interface RichMetadataRow {
  item_id: number;
  media_type: MediaType;
  kp_id: number;
  facts: KpFact[] | null;
  awards: KpAward[] | null;
  box_office: KpBoxOffice[] | null;
  distributions: KpDistribution[] | null;
  relations: KpRelation[] | null;
  videos: KpVideo[] | null;
  staff: KpStaff[] | null;
  staff_total: number | null;
  updated_at: string;
}

export const richIncludeValues = new Set([
  "facts",
  "awards",
  "economics",
  "premieres",
  "relations",
  "videos",
  "staff",
]);

const HTML_ENTITIES: Record<string, string> = {
  "&laquo;": "«",
  "&raquo;": "»",
  "&quot;": "\"",
  "&amp;": "&",
  "&lt;": "<",
  "&gt;": ">",
  "&#39;": "'",
  "&nbsp;": " ",
};

/** Defensive plain-text conversion for facts written by older imports. */
export function cleanFactText(value: string): string {
  return value
    .replace(/<[^>]*>/g, " ")
    .replace(/&(?:laquo|raquo|quot|amp|lt|gt|#39|nbsp);/g, (entity) => HTML_ENTITIES[entity] ?? entity)
    .replace(/\s+/g, " ")
    .replace(/\s+([.,;:!?])/g, "$1")
    .trim();
}

export function relationCounts(items: readonly KpRelation[]): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const item of items) {
    const type = item.relationType || "OTHER";
    counts[type] = (counts[type] ?? 0) + 1;
  }
  return counts;
}

export interface LocalRelationIds {
  id: number;
  imdb_id: string | null;
}

/** Add canonical TMDB/IMDb ids to Kinopoisk relation cards at response time. */
export function attachLocalRelationIds(
  relations: readonly KpRelation[],
  rows: ReadonlyMap<number, LocalRelationIds>,
): KpRelation[] {
  return relations.map((relation) => {
    const row = rows.get(relation.kinopoiskId);
    return {
      ...relation,
      tmdbId: row?.id ?? null,
      imdbId: row?.imdb_id ?? null,
    };
  });
}

export function filterRelations(
  items: readonly KpRelation[],
  typesValue: string | null,
  limitValue: number,
): KpRelation[] {
  const types = new Set(
    (typesValue ?? "")
      .split(",")
      .map((value) => value.trim().toUpperCase())
      .filter(Boolean),
  );
  const filtered = types.size ? items.filter((item) => types.has(item.relationType.toUpperCase())) : [...items];
  return filtered.slice(0, Math.max(1, Math.min(1000, limitValue)));
}

const GENERIC_TRAILER_NAMES = new Set([
  "трейлер",
  "трейлер (русский язык)",
  "трейлер (дублированный)",
  "русский трейлер",
  "трейлер hd",
]);

/** Hide the obvious main-trailer duplicate when TMDB already has a trailer. */
export function dedupeVideos(videos: readonly KpVideo[], hasTmdbTrailer: boolean): KpVideo[] {
  if (!hasTmdbTrailer) return [...videos];
  return videos.filter((video) => !GENERIC_TRAILER_NAMES.has((video.name ?? "").trim().toLowerCase()));
}

type ReleaseSummary = Record<string, string | null | undefined>;

function releaseSummary(value: unknown): ReleaseSummary {
  if (!value || typeof value !== "object" || Array.isArray(value)) return {};
  const result: ReleaseSummary = {};
  for (const key of ["world", "theatrical", "russia", "digital", "physical", "tv", "digitalRu", "physicalRu"]) {
    const item = (value as Record<string, unknown>)[key];
    if (typeof item === "string" && /^\d{4}-\d{2}-\d{2}$/.test(item.slice(0, 10))) {
      result[key] = item.slice(0, 10);
    }
  }
  return result;
}

export function premieresForTitle(
  row: Pick<
    TitleRow,
    | "mapping_status"
    | "kp_premiere_world"
    | "kp_premiere_ru"
    | "kp_premiere_digital"
    | "kp_premiere_dvd"
    | "kp_premiere_bluray"
    | "kp_distributors"
    | "tmdb_release_dates"
  >,
) {
  // A conflict/unverified KP mapping must not leak its premiere data.  Rows
  // without a mapping status are legacy verified rows.
  const kpAllowed = row.mapping_status === undefined || row.mapping_status === null || row.mapping_status === "verified";
  const kpWorld = kpAllowed ? row.kp_premiere_world : null;
  const kpRussia = kpAllowed ? row.kp_premiere_ru : null;
  const kpDigital = kpAllowed ? row.kp_premiere_digital : null;
  const kpDvd = kpAllowed ? row.kp_premiere_dvd : null;
  const kpBluray = kpAllowed ? row.kp_premiere_bluray : null;
  const kpDistributors = kpAllowed ? row.kp_distributors : null;
  const tmdb = releaseSummary(row.tmdb_release_dates);
  const world = kpWorld ?? tmdb.world ?? null;
  const russia = kpRussia ?? tmdb.russia ?? null;
  const digital = kpDigital ?? tmdb.digital ?? null;
  const dvd = kpDvd ?? null;
  const bluray = kpBluray ?? null;
  const physical = tmdb.physical ?? null;
  return {
    world,
    russia,
    digital,
    dvd,
    bluray,
    physical,
    distributors: kpDistributors ?? [],
    sources: {
      world: kpWorld ? "kinopoisk" : tmdb.world ? "tmdb" : null,
      russia: kpRussia ? "kinopoisk" : tmdb.russia ? "tmdb" : null,
      digital: kpDigital ? "kinopoisk" : tmdb.digital ? "tmdb" : null,
      dvd: kpDvd ? "kinopoisk" : null,
      bluray: kpBluray ? "kinopoisk" : null,
      physical: tmdb.physical ? "tmdb" : null,
    },
    tmdb: {
      world: tmdb.world ?? null,
      theatrical: tmdb.theatrical ?? null,
      russia: tmdb.russia ?? null,
      digital: tmdb.digital ?? null,
      digitalRu: tmdb.digitalRu ?? null,
      physical: tmdb.physical ?? null,
      physicalRu: tmdb.physicalRu ?? null,
      tv: tmdb.tv ?? null,
    },
  };
}

export function boxOfficeSummary(items: readonly KpBoxOffice[] | null | undefined) {
  const list = items ?? [];
  const budget = list.find((item) => item.type === "BUDGET") ?? null;
  const world = list.find((item) => item.type === "WORLD") ?? null;
  return {
    budget: budget?.amount ?? null,
    revenue: world?.amount ?? null,
    currency: budget?.currencyCode ?? world?.currencyCode ?? null,
    items: list,
  };
}

function positiveAmount(value: string | number | null | undefined): number | null {
  const number = typeof value === "number" ? value : Number(value ?? 0);
  return Number.isFinite(number) && number > 0 ? number : null;
}

function positiveString(value: string | number | null | undefined): string | null {
  const number = positiveAmount(value);
  return number === null ? null : String(number);
}

/** Kinopoisk box office first, TMDB worldwide budget/revenue as a fallback. */
export function boxOfficeForTitle(
  row: Pick<TitleRow, "budget" | "revenue">,
  rich: RichMetadataRow | null,
) {
  const kpSummary = boxOfficeSummary(rich?.box_office);
  if (kpSummary.items.length) {
    return {
      ...kpSummary,
      items: kpSummary.items.map((item) => ({ ...item, source: "kinopoisk" as const })),
      source: "kinopoisk" as const,
    };
  }
  const budget = positiveAmount(row.budget);
  const revenue = positiveAmount(row.revenue);
  const items: KpBoxOffice[] = [];
  if (budget) {
    items.push({ type: "BUDGET", amount: budget, currencyCode: "USD", name: "US Dollar", symbol: "$", source: "tmdb" });
  }
  if (revenue) {
    items.push({ type: "WORLD", amount: revenue, currencyCode: "USD", name: "US Dollar", symbol: "$", source: "tmdb" });
  }
  return {
    budget,
    revenue,
    currency: items.length ? "USD" : null,
    items,
    source: items.length ? "tmdb" as const : null,
  };
}

export interface KpPersonFilm {
  filmId: number;
  nameRu: string | null;
  nameEn: string | null;
  year: number | null;
  rating: number | null;
  professionKey: string | null;
  description: string | null;
  general: boolean;
}

export interface KpPersonRow {
  kp_person_id: number;
  name_ru: string | null;
  name_en: string | null;
  sex: string | null;
  web_url: string | null;
  poster_url: string | null;
  growth: number | null;
  birthday: string | null;
  death: string | null;
  age: number | null;
  birthplace: string | null;
  deathplace: string | null;
  spouses: Array<Record<string, unknown>>;
  has_awards: number | null;
  profession: string | null;
  facts: string[];
  films: KpPersonFilm[];
  checked_at?: string | null;
  updated_at: string;
}

function objectValue(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

function textValue(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function russianValue(value: unknown): string | null {
  const text = textValue(value);
  return text && hasCyrillic(text) ? text : null;
}

function englishValue(value: unknown): string | null {
  const text = textValue(value);
  return text && !hasCyrillic(text) ? text : null;
}

function integerValue(value: unknown, minimum = 0, maximum?: number): number | null {
  const parsed = typeof value === "number" ? value : Number(value);
  if (!Number.isInteger(parsed) || parsed < minimum) return null;
  if (maximum !== undefined && parsed > maximum) return null;
  return parsed;
}

function numberValue(value: unknown, minimum = 0, maximum?: number): number | null {
  const parsed = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(parsed) || parsed < minimum) return null;
  if (maximum !== undefined && parsed > maximum) return null;
  return parsed;
}

function dateValue(value: unknown): string | null {
  const text = textValue(value);
  if (!text) return null;
  const date = text.slice(0, 10);
  return /^\d{4}-\d{2}-\d{2}$/.test(date) ? date : null;
}

function httpUrl(value: unknown): string | null {
  const text = textValue(value);
  if (!text) return null;
  try {
    const parsed = new URL(text);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? text : null;
  } catch {
    return null;
  }
}

/** Pure parser for GET /api/v1/staff/{id} from Kinopoisk. */
export function parseKpPerson(payload: unknown): KpPersonRow | null {
  const source = objectValue(payload);
  if (!source) return null;
  const kpPersonId = integerValue(source.personId, 1);
  if (!kpPersonId) return null;
  const facts = Array.isArray(source.facts)
    ? source.facts.map((value) => textValue(value)).filter((value): value is string => Boolean(value)).map(cleanFactText)
    : [];
  const spouses = Array.isArray(source.spouses)
    ? source.spouses.map(objectValue).filter((value): value is Record<string, unknown> => Boolean(value))
    : [];
  const films: KpPersonFilm[] = [];
  for (const film of Array.isArray(source.films) ? source.films : []) {
    const row = objectValue(film);
    if (!row) continue;
    const filmId = integerValue(row.filmId, 1);
    if (!filmId) continue;
    films.push({
      filmId,
      nameRu: russianValue(row.nameRu),
      nameEn: englishValue(row.nameEn),
      year: integerValue(row.year, 1800, 2200),
      rating: numberValue(row.rating, 0, 10),
      professionKey: textValue(row.professionKey),
      description: textValue(row.description),
      general: Boolean(row.general),
    });
    if (films.length >= 500) break;
  }
  return {
    kp_person_id: kpPersonId,
    name_ru: russianValue(source.nameRu),
    name_en: englishValue(source.nameEn),
    sex: textValue(source.sex),
    web_url: httpUrl(source.webUrl),
    poster_url: httpUrl(source.posterUrl),
    growth: integerValue(source.growth, 50, 300),
    birthday: dateValue(source.birthday),
    death: dateValue(source.death),
    age: integerValue(source.age, 0, 150),
    birthplace: textValue(source.birthplace),
    deathplace: textValue(source.deathplace),
    spouses,
    has_awards: integerValue(source.hasAwards, 0),
    profession: textValue(source.profession),
    facts,
    films,
    updated_at: new Date().toISOString(),
  };
}

export function personResource(row: KpPersonRow) {
  return {
    id: { kinopoisk: row.kp_person_id },
    name: { ru: row.name_ru, en: row.name_en },
    sex: row.sex,
    webUrl: row.web_url,
    photo: row.poster_url,
    growth: row.growth,
    birthday: row.birthday,
    death: row.death,
    age: row.age,
    birthPlace: row.birthplace,
    deathPlace: row.deathplace,
    spouses: row.spouses ?? [],
    hasAwards: row.has_awards,
    profession: row.profession,
    facts: row.facts ?? [],
    films: row.films ?? [],
    updatedAt: row.updated_at,
  };
}

const PROFESSION_LABELS: Record<string, string> = {
  actor: "Актеры",
  director: "Режиссеры",
};

/** Kinopoisk staff poster URLs are deterministic from the staff id. */
export function kpStaffPosterUrl(staffId: number | null | undefined): string | null {
  return staffId && staffId > 0
    ? `https://st.kp.yandex.net/images/actor_iphone/iphone360_${staffId}.jpg`
    : null;
}


function normalizedPersonName(value: string | null | undefined): string {
  return (value ?? "").toLocaleLowerCase("ru").replace(/[^\p{L}\p{N}]+/gu, " ").trim();
}

/**
 * Merge Kinopoisk staff with TMDB credits without mixing their id spaces.
 * KP entries keep their staffId; TMDB entries get tmdbId and staffId=null.
 * A person present in both lists is kept once, preferring the KP spelling.
 */
export function mergeStaffAndCredits(
  staff: readonly KpStaff[] | null | undefined,
  credits: readonly TitleCredit[] | null | undefined,
): KpStaff[] {
  const result: KpStaff[] = (staff ?? []).map((person) => ({
    ...person,
    staffId: person.staffId ?? null,
    tmdbId: person.tmdbId ?? null,
    source: person.source ?? "kinopoisk",
    posterUrl: person.posterUrl ?? kpStaffPosterUrl(person.staffId),
  }));
  const names = new Set<string>();
  for (const person of result) {
    for (const name of [person.nameRu, person.nameEn]) {
      const key = normalizedPersonName(name);
      if (key) names.add(key);
    }
  }
  for (const credit of credits ?? []) {
    if (credit.profession !== "actor" && credit.profession !== "director") continue;
    const creditNames = [credit.name_ru, credit.name_en].map(normalizedPersonName).filter(Boolean);
    if (creditNames.some((name) => names.has(name))) continue;
    const description = credit.character_ru ?? credit.character_en ?? null;
    result.push({
      staffId: null,
      tmdbId: credit.id,
      source: "tmdb",
      nameRu: credit.name_ru,
      nameEn: credit.name_en,
      description,
      posterUrl: credit.profile_path,
      professionText: PROFESSION_LABELS[credit.profession] ?? credit.profession,
      professionKey: credit.profession === "actor" ? "ACTOR" : "DIRECTOR",
    });
    for (const name of creditNames) names.add(name);
  }
  return result;
}

export const MAX_ACTOR_CREDITS = 40;

/** Keep every crew member but show at most 40 actors in merged staff. */
export function capActorCredits(staff: readonly KpStaff[]): KpStaff[] {
  let actors = 0;
  const result: KpStaff[] = [];
  for (const person of staff) {
    if (person.professionKey === "ACTOR") {
      actors += 1;
      if (actors > MAX_ACTOR_CREDITS) continue;
    }
    result.push(person);
  }
  return result;
}


export function richMetadataForTitle(
  row: TitleRow,
  rich: RichMetadataRow | null,
  include: ReadonlySet<string>,
  credits: readonly TitleCredit[] = [],
): Record<string, unknown> {
  const result: Record<string, unknown> = {};
  if (include.has("economics")) {
    const boxOffice = boxOfficeForTitle(row, rich);
    const kpBudget = boxOffice.items.some((item) => item.type === "BUDGET" && item.source === "kinopoisk");
    const kpRevenue = boxOffice.items.some((item) => item.type === "WORLD" && item.source === "kinopoisk");
    result.economics = {
      budget: positiveString(row.budget),
      revenue: positiveString(row.revenue),
      boxOffice: boxOffice.items,
      sources: {
        budget: kpBudget ? "kinopoisk" : positiveAmount(row.budget) ? "tmdb" : null,
        revenue: kpRevenue ? "kinopoisk" : positiveAmount(row.revenue) ? "tmdb" : null,
        boxOffice: boxOffice.source,
      },
    };
  }
  if (include.has("premieres")) result.premieres = premieresForTitle(row);
  if (include.has("facts")) {
    result.facts = (rich?.facts ?? []).map((fact) => ({
      ...fact,
      text: cleanFactText(fact.text),
    }));
  }
  if (include.has("awards")) result.awards = rich?.awards ?? [];
  if (include.has("relations")) {
    const relations = rich?.relations ?? [];
    result.relations = relations;
    result.relationCounts = relationCounts(relations);
  }
  if (include.has("videos")) {
    result.videos = dedupeVideos(
      rich?.videos ?? [],
      Boolean(row.trailer_key_ru || row.trailer_key_en),
    );
  }
  if (include.has("staff")) {
    const merged = mergeStaffAndCredits(rich?.staff, credits);
    const staff = capActorCredits(merged);
    const tmdbOnly = Math.max(0, merged.length - (rich?.staff?.length ?? 0));
    result.staff = staff;
    result.staffTotal = (rich?.staff_total ?? rich?.staff?.length ?? 0) + tmdbOnly;
  }
  return result;
}
