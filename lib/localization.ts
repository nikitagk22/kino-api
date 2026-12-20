import { COUNTRY_EN, GENRE_EN } from "./localization-data";
import { COUNTRY_CODE_EN, COUNTRY_CODE_RU } from "./country-codes";

export type Locale = "ru" | "en";

export interface RequestLocale {
  /** The first language requested by the client (may be unsupported). */
  requested: string;
  /** The language we can actually serve: ru or en. */
  language: Locale;
}

const CYRILLIC_RE = /[А-Яа-яЁё]/;

const GENRE_LOOKUP = new Map(
  Object.entries(GENRE_EN).map(([name, translation]) => [name.toLocaleLowerCase("ru"), translation]),
);
const GENRE_RU_LOOKUP = new Map<string, string[]>();
for (const [name, translation] of Object.entries(GENRE_EN)) {
  const key = normalizeKey(translation);
  const values = GENRE_RU_LOOKUP.get(key) ?? [];
  values.push(name.toLocaleLowerCase("ru"));
  GENRE_RU_LOOKUP.set(key, values);
}
const COUNTRY_LOOKUP = new Map(
  Object.entries(COUNTRY_EN).map(([name, translation]) => [name.toLocaleLowerCase("ru"), translation]),
);

// Legacy rows sometimes store an English country name in countries_ru.  The
// reverse dictionary normalizes those values for Russian responses without a
// database backfill.  Prefer the shortest Russian name when several aliases
// map to the same English value.
const COUNTRY_RU_LOOKUP = new Map<string, string>();
for (const [name, translation] of Object.entries(COUNTRY_EN)) {
  if (!CYRILLIC_RE.test(name)) continue;
  const key = normalizeKey(translation);
  const current = COUNTRY_RU_LOOKUP.get(key);
  if (!current || name.length < current.length) COUNTRY_RU_LOOKUP.set(key, name);
}

const COUNTRY_CODE_RU_LOOKUP = new Map<string, string>();
for (const [code, name] of Object.entries(COUNTRY_CODE_RU)) {
  const key = normalizeKey(name);
  if (!COUNTRY_CODE_RU_LOOKUP.has(key)) COUNTRY_CODE_RU_LOOKUP.set(key, code);
}
const COUNTRY_CODE_EN_LOOKUP = new Map<string, string>();
for (const [code, name] of Object.entries(COUNTRY_CODE_EN)) {
  const key = normalizeKey(name);
  if (!COUNTRY_CODE_EN_LOOKUP.has(key)) COUNTRY_CODE_EN_LOOKUP.set(key, code);
}

function normalizeKey(value: string): string {
  return value.trim().toLocaleLowerCase("ru").replace(/ё/g, "е").replace(/\s+/g, " ");
}

const KNOWN_GENRE_KEYS = new Set(Object.keys(GENRE_EN).map(normalizeKey));

/** True only for genres present in the supported localization dictionary. */
export function isKnownGenre(value: string): boolean {
  const key = normalizeKey(value);
  if (!key) return false;
  return KNOWN_GENRE_KEYS.has(key) || GENRE_RU_LOOKUP.has(key);
}

export function hasCyrillic(value: string | null | undefined): boolean {
  return Boolean(value && CYRILLIC_RE.test(value));
}

function localeBase(value: string): string | null {
  const base = value.trim().toLocaleLowerCase().split(/[-_]/)[0];
  return base === "ru" || base === "en" ? base : null;
}

/**
 * Collapse an arbitrary client locale to the small supported cache-key space.
 * Only ru/en (and the implicit multi-language mode via null) affect output.
 */
export function normalizeLocale(locale: RequestLocale | null): RequestLocale | null {
  if (!locale) return null;
  const language: Locale = locale.language === "ru" ? "ru" : "en";
  const requested = localeBase(locale.requested) ?? language;
  return { requested, language };
}

export function parseAcceptLanguage(
  header: string | null,
  override: string | null = null,
): RequestLocale | null {
  const explicit = override?.trim().toLocaleLowerCase();
  if (explicit) {
    const base = localeBase(explicit);
    if (base) return { requested: base, language: base as Locale };
    // Unsupported explicit language falls back to English, but is normalized
    // to the supported value so it cannot create unbounded cache keys.
    return { requested: "en", language: "en" };
  }
  if (!header) return null;

  const tags = header
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean)
    .map((part) => {
      const [tag, ...parameters] = part.split(";").map((value) => value.trim());
      const q = parameters
        .map((parameter) => /^q=([0-9.]+)$/i.exec(parameter))
        .find(Boolean)?.[1];
      return { tag: tag.toLocaleLowerCase(), q: q === undefined ? 1 : Number(q) };
    })
    .filter((entry) => entry.tag !== "*" && Number.isFinite(entry.q) && entry.q > 0)
    .sort((left, right) => right.q - left.q);

  const rawRequested = tags[0]?.tag.split(/[-_]/)[0] ?? null;
  if (!rawRequested) return null;
  const supported = tags
    .map((entry) => entry.tag.split(/[-_]/)[0])
    .find((language) => language === "ru" || language === "en");
  const language = (supported as Locale | undefined) ?? "en";
  const requested = localeBase(rawRequested) ?? language;
  return { requested, language };
}

export function requestLocale(
  request: { headers: { get(name: string): string | null }; nextUrl: { searchParams: { get(name: string): string | null } } },
): RequestLocale | null {
  return parseAcceptLanguage(
    request.headers.get("accept-language"),
    request.nextUrl.searchParams.get("lang"),
  );
}

export function localeKey(locale: RequestLocale | null): string {
  const normalized = normalizeLocale(locale);
  return normalized ? `${normalized.requested}:${normalized.language}` : "multi";
}

export function labelLocale(locale: RequestLocale | null): Locale {
  return locale?.language ?? "ru";
}

export function localizeGenre(name: string, locale: RequestLocale | null): string {
  if (labelLocale(locale) !== "en") return name;
  return GENRE_LOOKUP.get(normalizeKey(name)) ?? name;
}

export function genreNamesForDb(name: string): string[] {
  const key = normalizeKey(name);
  if (!key) return [];
  return GENRE_RU_LOOKUP.get(key) ?? [key];
}

export function localizeCountry(name: string, locale: RequestLocale | null): string {
  if (labelLocale(locale) === "en") {
    return COUNTRY_LOOKUP.get(normalizeKey(name)) ?? name;
  }
  return COUNTRY_RU_LOOKUP.get(normalizeKey(name)) ?? name;
}

export function localizeCountryCode(code: string, locale: RequestLocale | null): string {
  const normalized = code.trim().toUpperCase();
  if (!normalized) return "";
  if (labelLocale(locale) === "en") return COUNTRY_CODE_EN[normalized] ?? normalized;
  return COUNTRY_CODE_RU[normalized] ?? normalized;
}

export function countryCodeForName(name: string, locale: RequestLocale | null): string | null {
  const trimmed = name.trim();
  const upper = trimmed.toUpperCase();
  if (/^[A-Z]{2}$/.test(upper) && (COUNTRY_CODE_EN[upper] || COUNTRY_CODE_RU[upper])) {
    return upper;
  }
  const key = normalizeKey(trimmed);
  if (!key) return null;
  if (labelLocale(locale) === "en") {
    return COUNTRY_CODE_EN_LOOKUP.get(key) ?? COUNTRY_CODE_RU_LOOKUP.get(key) ?? null;
  }
  return COUNTRY_CODE_RU_LOOKUP.get(key) ?? COUNTRY_CODE_EN_LOOKUP.get(key) ?? null;
}

export function splitLocalized(
  value: string | null | undefined,
  locale: RequestLocale | null,
  translate: (name: string, locale: RequestLocale | null) => string,
): string[] {
  return (value ?? "")
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean)
    .map((part) => translate(part, locale));
}
