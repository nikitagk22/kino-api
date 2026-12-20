export type View = "full" | "compact";

export type ViewKind =
  | "title-list"
  | "title-search"
  | "title-latest"
  | "title-detail"
  | "title-batch"
  | "title-ranked"
  | "anime-list"
  | "filmography"
  | "calendar"
  | "collection"
  | "seasons"
  | "episodes"
  | "anime-episodes"
  | "markers"
  | "season-markers";

type Obj = Record<string, any>;

export function parseView(value: string | null): View | "invalid" {
  if (value === null || value.trim() === "") return "full";
  const normalized = value.trim().toLowerCase();
  if (normalized === "full" || normalized === "compact") return normalized;
  return "invalid";
}

export function viewKindForPath(path: string[]): ViewKind | null {
  if (path.length === 1 && path[0] === "titles") return "title-list";
  if (path.join("/") === "titles/search") return "title-search";
  if (path.join("/") === "titles/latest") return "title-latest";
  if (path.join("/") === "anime") return "anime-list";
  if (path[0] === "titles" && path[1] === "by" && path.length === 4) return "title-detail";
  if (path[0] === "titles" && path.length === 4 && (path[3] === "similar" || path[3] === "recommendations")) {
    return "title-ranked";
  }
  if (path[0] === "people" && path.length === 3 && path[2] === "filmography") return "filmography";
  if (path.join("/") === "releases/calendar") return "calendar";
  if (path[0] === "collections" && (
    path.length === 2
    || path.length === 3
    || (path.length === 4 && path[1] === "tmdb" && path[2] === "lists")
  )) return "collection";
  if (path[0] === "tv" && path[1] === "by" && path.length === 5 && path[4] === "seasons") return "seasons";
  if (path[0] === "tv" && path[1] === "by" && path.length === 7 && path[6] === "episodes") return "episodes";
  if (path[0] === "anime" && path[1] === "mappings" && path[2] === "by" && path.length === 6 && path[5] === "episodes") {
    return "anime-episodes";
  }
  if (path[0] === "titles" && path[1] === "by" && path.length === 5 && path[4] === "skip-markers") {
    return "markers";
  }
  if (path[0] === "titles" && path.length === 4 && path[3] === "skip-markers") return "markers";
  if (path[0] === "tv" && path[1] === "by" && path.length === 7 && path[6] === "skip-markers") {
    return "season-markers";
  }
  if (path[0] === "tv" && path[1] === "by" && path.length === 9 && path[8] === "skip-markers") {
    return "markers";
  }
  return null;
}

export function viewSupportsInclude(kind: ViewKind): boolean {
  return kind === "title-detail" || kind === "title-batch";
}

function pick(source: Obj, keys: readonly string[]): Obj {
  const out: Obj = {};
  for (const key of keys) {
    if (key in source) out[key] = source[key];
  }
  return out;
}

function compactId(value: unknown): Obj {
  if (!value || typeof value !== "object") return {};
  return Object.fromEntries(
    Object.entries(value as Obj).filter(([, entry]) => entry !== null && entry !== undefined),
  );
}

function compactTitle(value: unknown): Obj {
  return value && typeof value === "object" ? { ...(value as Obj) } : { original: null };
}

function primaryRating(ratings: Obj): Obj | null {
  if (ratings.primary !== undefined) return ratings.primary ?? null;
  for (const source of ["tmdb", "imdb", "kinopoisk"] as const) {
    const entry = ratings[source];
    if (entry && typeof entry === "object" && entry.value != null) {
      return { source, ...entry };
    }
  }
  if (ratings.shikimori != null) return { source: "shikimori", value: ratings.shikimori, votes: null };
  if (ratings.myAnimeList != null) return { source: "myanimelist", value: ratings.myAnimeList, votes: null };
  return null;
}

function compactRatings(value: unknown, mode: "primary" | "detail" | "anime", omit = false): Obj | undefined {
  if (omit) return undefined;
  const ratings = value && typeof value === "object" ? value as Obj : {};
  if (mode === "primary") return { primary: primaryRating(ratings) };
  if (mode === "anime") {
    return {
      primary: primaryRating(ratings),
      shikimori: ratings.shikimori ?? null,
      myAnimeList: ratings.myAnimeList ?? null,
    };
  }
  return {
    primary: primaryRating(ratings),
    tmdb: ratings.tmdb ?? null,
    kinopoisk: ratings.kinopoisk ?? null,
    imdb: ratings.imdb ?? null,
    shikimori: ratings.shikimori ?? null,
    myAnimeList: ratings.myAnimeList ?? null,
  };
}

function compactImages(value: unknown, mode: "poster" | "detail" | "anime"): Obj {
  const images = value && typeof value === "object" ? value as Obj : {};
  if (mode === "poster") return { poster: images.posterW342 ?? images.poster ?? null };
  if (mode === "anime") {
    return {
      poster: images.posterW342 ?? images.poster ?? null,
      posterW342: images.posterW342 ?? null,
    };
  }
  return pick(images, ["poster", "posterW342", "backdrop", "cover", "logo"]);
}

function compactCard(item: Obj, options: {
  genres?: boolean;
  releaseDate?: boolean;
  ratings?: "primary" | false;
  poster?: boolean;
  recommendationScore?: boolean;
} = {}): Obj {
  const release: Obj = { year: item.release?.year ?? null };
  if (options.releaseDate) release.date = item.release?.date ?? null;
  return {
    id: compactId(item.id),
    type: item.type,
    title: compactTitle(item.title),
    release,
    ...(options.genres ? { genres: item.genres ?? [] } : {}),
    countries: item.countries ?? [],
    ...(options.ratings === false ? {} : { ratings: compactRatings(item.ratings, "primary") }),
    ...(options.poster === false ? {} : { images: compactImages(item.images, "poster") }),
    ...(options.recommendationScore && item.recommendationScore !== undefined
      ? { recommendationScore: item.recommendationScore }
      : {}),
  };
}

function compactDetail(item: Obj): Obj {
  return {
    id: compactId(item.id),
    type: item.type,
    title: compactTitle(item.title),
    ...(item.description ? { description: item.description } : {}),
    release: {
      year: item.release?.year ?? null,
      date: item.release?.date ?? null,
      status: item.release?.status ?? null,
      runtimeMinutes: item.release?.runtimeMinutes ?? null,
      ageRating: item.release?.ageRating ?? null,
    },
    genres: item.genres ?? [],
    countries: item.countries ?? [],
    ratings: compactRatings(item.ratings, "detail"),
    images: compactImages(item.images, "detail"),
    ...(item.anime && (item.anime.genres?.length || item.anime.studios?.length)
      ? { anime: item.anime }
      : {}),
  };
}

function compactAnimeCard(item: Obj): Obj {
  return {
    id: compactId(item.id),
    type: item.type,
    title: compactTitle(item.title),
    release: item.release ?? {},
    genres: item.genres ?? [],
    countries: item.countries ?? [],
    ratings: compactRatings(item.ratings, "anime"),
    images: compactImages(item.images, "anime"),
    ...(item.anime ? { anime: item.anime } : {}),
  };
}

function compactSeason(item: Obj): Obj {
  const mappings = Array.isArray(item.anime_mappings)
    ? item.anime_mappings.map((mapping: Obj) => pick(mapping, [
        "mal_id", "episode_offset", "anilist_id", "anidb_id", "kitsu_id", "tvdb_id",
      ]))
    : item.anime_mappings;
  return {
    season_number: item.season_number,
    name_ru: item.name_ru ?? null,
    name_en: item.name_en ?? null,
    episode_count: item.episode_count ?? null,
    air_date: item.air_date ?? null,
    poster_path: item.poster_path ?? null,
    kinopoisk_id: item.kinopoisk_id ?? null,
    myanimelist_id: item.myanimelist_id ?? null,
    anime_mappings: mappings ?? null,
  };
}

function compactEpisode(item: Obj): Obj {
  const mapping = item.anime_mapping && typeof item.anime_mapping === "object"
    ? pick(item.anime_mapping, [
        "mal_id", "mal_episode_number", "episode_offset", "anilist_id", "anidb_id",
        "tvdb_id", "filler_type", "is_filler", "scene", "anidb", "tvdb",
      ])
    : item.anime_mapping ?? null;
  return {
    ...pick(item, [
      "episode_number", "name_ru", "name_en", "air_date", "runtime",
      "rating_tmdb", "rating_imdb", "still_path", "introdb_status",
    ]),
    anime_mapping: mapping,
  };
}

function stripDeep(value: unknown, keys: ReadonlySet<string>): unknown {
  if (Array.isArray(value)) return value.map((entry) => stripDeep(entry, keys));
  if (!value || typeof value !== "object") return value;
  const out: Obj = {};
  for (const [key, entry] of Object.entries(value as Obj)) {
    if (keys.has(key)) continue;
    out[key] = stripDeep(entry, keys);
  }
  return out;
}

export function projectPayload(payload: any, kind: ViewKind): any {
  if (!payload || typeof payload !== "object") return payload;
  const data = payload.data;
  let projected: any = payload;

  switch (kind) {
    case "title-list":
      projected = { ...payload, data: Array.isArray(data) ? data.map((item) => compactCard(item, { genres: true })) : data };
      break;
    case "title-search":
      projected = { ...payload, data: Array.isArray(data) ? data.map((item) => compactCard(item)) : data };
      break;
    case "title-latest":
      projected = { ...payload, data: Array.isArray(data) ? data.map((item) => compactCard(item, { releaseDate: true })) : data };
      break;
    case "title-detail":
      projected = { ...payload, data: compactDetail(data) };
      break;
    case "title-batch":
      projected = { ...payload, data: Array.isArray(data) ? data.map((item) => item ? compactCard(item) : null) : data };
      break;
    case "title-ranked":
      projected = { ...payload, data: Array.isArray(data) ? data.map((item) => compactCard(item, { genres: true, recommendationScore: true })) : data };
      break;
    case "anime-list":
      projected = { ...payload, data: Array.isArray(data) ? data.map(compactAnimeCard) : data };
      break;
    case "filmography":
      projected = {
        ...payload,
        data: Array.isArray(data)
          ? data.map((item) => ({
              ...compactCard(item, { poster: true, ratings: false }),
              credit: item.credit ?? null,
            }))
          : data,
      };
      break;
    case "calendar":
      projected = {
        ...payload,
        data: Array.isArray(data)
          ? data.map((item) => compactCard(item, { releaseDate: true, ratings: false }))
          : data,
      };
      break;
    case "collection":
      projected = {
        ...payload,
        data: Array.isArray(data)
          ? data.map((item) => {
              const { description, ...rest } = item;
              return rest;
            })
          : data,
      };
      break;
    case "seasons":
      projected = { ...payload, data: Array.isArray(data) ? data.map(compactSeason) : data };
      break;
    case "episodes":
      projected = { ...payload, data: Array.isArray(data) ? data.map(compactEpisode) : data };
      break;
    case "anime-episodes":
      projected = {
        ...payload,
        data: Array.isArray(data)
          ? data.map((item) => stripDeep(item, new Set(["overview_ru", "overview_en", "still_path", "scene_names"])))
          : data,
      };
      break;
    case "markers":
      projected = { ...payload, providerData: undefined, variants: undefined };
      projected = JSON.parse(JSON.stringify(projected));
      break;
    case "season-markers":
      projected = {
        ...payload,
        data: Array.isArray(data)
          ? data.map((item) => ({
              episodeNumber: item.episodeNumber,
              data: item.data ?? null,
              meta: item.meta ?? {},
            }))
          : data,
      };
      break;
  }

  if (projected && typeof projected === "object" && projected.meta && typeof projected.meta === "object") {
    projected.meta = { ...projected.meta, view: "compact" };
  }
  return projected;
}
