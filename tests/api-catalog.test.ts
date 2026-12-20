import { describe, expect, it } from "vitest";
import packageJson from "../package.json";
import { GET } from "../app/openapi.json/route";
import { endpoints, localizedEndpointIds } from "../lib/api-catalog";

function responseExample(operation: any) {
  const content = operation.responses["200"].content["application/json"];
  return content.examples ? content.examples.default.value : content.example;
}

function compactExample(operation: any) {
  return operation.responses["200"].content["application/json"].examples.compact.value;
}

describe("API catalog and OpenAPI", () => {
  it("keeps endpoint ids and method/path pairs unique", () => {
    expect(new Set(endpoints.map((endpoint) => endpoint.id)).size).toBe(endpoints.length);
    expect(new Set(endpoints.map((endpoint) => `${endpoint.method} ${endpoint.path}`)).size).toBe(endpoints.length);
  });

  it("contains only public API documentation without technical implementation details", async () => {
    const document = await GET().json();
    expect(document.paths["/api/v1/catalog-sync/version"]).toBeUndefined();
    expect(document.paths["/api/v1/catalog-sync/manifest.json"]).toBeUndefined();
    expect(document.paths["/api/v1/catalog-sync/files/{name}"]).toBeUndefined();
    const serialized = JSON.stringify(document);
    for (const forbidden of [
      "catalog-sync",
      "kp_collections",
      "api_response_cache",
      "schema_hash",
      "X-Sync-Key",
      "CATALOG_SYNC",
      "export-dir",
      "symlink",
      "export_seq",
      "prev_seq",
      "personResource",
      "aggregate_credits",
      "DATABASE_URL",
      "PostgreSQL",
      "миграц",
      "в БД",
      "кэшируется",
      "кешируется",
    ]) {
      expect(serialized, forbidden).not.toContain(forbidden);
    }
  });

  it("documents every path placeholder as a required path parameter", () => {
    for (const endpoint of endpoints) {
      const placeholders = [...endpoint.path.matchAll(/\{([^}]+)\}/g)].map((match) => match[1]).sort();
      const parameters = (endpoint.params ?? [])
        .filter((parameter) => parameter.in === "path" && parameter.required)
        .map((parameter) => parameter.name)
        .sort();
      expect(parameters, endpoint.path).toEqual(placeholders);
    }
  });

  it("publishes the package version and boolean parameter schemas", async () => {
    const document = await GET().json();
    expect(document.info.version).toBe(packageJson.version);
    const seasonMarkers = document.paths["/api/v1/tv/by/{source}/{id}/seasons/{season}/skip-markers"].get;
    const refresh = seasonMarkers.parameters.find((parameter: { name: string }) => parameter.name === "refresh");
    expect(refresh.schema).toEqual({ type: "boolean" });
    expect(refresh.example).toBe(false);
    const search = document.paths["/api/v1/titles/search"].get;
    const exact = search.parameters.find((parameter: { name: string }) => parameter.name === "exact");
    expect(exact.schema).toEqual({ type: "boolean" });
    const people = document.paths["/api/v1/people/by/{source}/{id}"].get;
    const peopleRefresh = people.parameters.find((parameter: { name: string }) => parameter.name === "refresh");
    expect(peopleRefresh.schema).toEqual({ type: "boolean" });
  });

  it("publishes both supported API-key authentication schemes", async () => {
    const document = await GET().json();
    expect(document.openapi).toBe("3.1.0");
    expect(document.components.securitySchemes).toMatchObject({
      bearerAuth: { type: "http", scheme: "bearer" },
      apiKeyAuth: { type: "apiKey", in: "header", name: "X-API-Key" },
    });
  });

  it("documents integer TMDB ids for similar and recommendations", async () => {
    const document = await GET().json();
    for (const path of ["/api/v1/titles/{type}/{id}/similar", "/api/v1/titles/{type}/{id}/recommendations"]) {
      const parameter = document.paths[path].get.parameters
        .find((item: { name: string }) => item.name === "id");
      expect(parameter.schema, path).toEqual({ type: "integer" });
      expect(parameter.example, path).toBe(550);
    }
  });

  it("documents the TMDB/Kinopoisk person source contract", async () => {
    const document = await GET().json();
    const operation = document.paths["/api/v1/people/by/{source}/{id}"].get;
    const sourceParam = operation.parameters.find((item: { name: string }) => item.name === "source");
    expect(sourceParam.schema).toEqual({ type: "string", enum: ["tmdb", "kinopoisk"] });
    expect(sourceParam.example).toBe("kinopoisk");
    expect(sourceParam.description).toContain('meta.source="tmdb"');
    expect(sourceParam.description).toContain('meta.source="kinopoisk"');
    expect(operation.description).not.toContain("personResource");
    expect(responseExample(operation).meta.source).toBe("kinopoisk");
    const person = document.paths["/api/v1/people/{id}"].get;
    expect(responseExample(person).meta).toEqual({ source: "tmdb" });
  });

  it("marks dynamic and defaulted catalog values in descriptions", async () => {
    const document = await GET().json();
    const stats = document.paths["/api/v1/stats"].get;
    expect(stats.description).toContain("иллюстративные");
    const relations = document.paths["/api/v1/titles/by/{source}/{id}/relations"].get;
    const limit = relations.parameters.find((item: { name: string }) => item.name === "limit");
    expect(limit.description).toContain("По умолчанию 500");
    const movieMarkers = document.paths["/api/v1/titles/by/{source}/{id}/skip-markers"].get;
    expect(movieMarkers.description).toContain("/api/v1/titles/{type}/{id}/skip-markers");
    const episodeMarkers = document.paths["/api/v1/tv/by/{source}/{id}/seasons/{season}/episodes/{episode}/skip-markers"].get;
    expect(episodeMarkers.description).toContain("/api/v1/tv/{id}/seasons/{season}/episodes/{episode}/skip-markers");
  });

  it("publishes filler_type, scene_names, and introdb_status in episode responses in OpenAPI", async () => {
    const document = await GET().json();
    const episodesPath = document.paths["/api/v1/tv/by/{source}/{id}/seasons/{season}/episodes"];
    expect(episodesPath).toBeDefined();
    const epExample = responseExample(episodesPath.get);
    expect(epExample.data[0].introdb_status).toBe("done");
    expect(epExample.data[0].anime_mapping.filler_type).toBe(null);
    expect(epExample.data[0].anime_mapping.is_filler).toBe(false);
    expect(epExample.data[0].anime_mapping.scene_names.season).toEqual(["Shiguang Dailiren"]);

    const singleEpPath = document.paths["/api/v1/tv/by/{source}/{id}/seasons/{season}/episodes/{episode}"];
    expect(singleEpPath).toBeDefined();
    const singleEpExample = responseExample(singleEpPath.get);
    expect(singleEpExample.data.introdb_status).toBe("done");
    expect(singleEpExample.data.anime_mapping.scene_names.season).toEqual(["Shiguang Dailiren"]);

    const animeEpPath = document.paths["/api/v1/anime/mappings/by/{source}/{id}/episodes"];
    expect(animeEpPath).toBeDefined();
    const animeEpExample = responseExample(animeEpPath.get);
    expect(animeEpExample.data[0].filler_type).toBe(null);
    expect(animeEpExample.data[0].is_filler).toBe(false);
    expect(animeEpExample.data[0].scene_names.season).toEqual(["Shiguang Dailiren"]);
  });

  it("documents multi-provider skip markers and their response metadata", async () => {
    const document = await GET().json();
    const markersPath = document.paths["/api/v1/tv/by/{source}/{id}/seasons/{season}/episodes/{episode}/skip-markers"];
    expect(markersPath).toBeDefined();
    const providers = markersPath.get.parameters.find((item: { name: string }) => item.name === "providers");
    expect(providers).toMatchObject({ in: "query" });
    expect(providers.description).toContain("introdb_app");
    expect(providers.description).toContain("providerData");
    expect(providers.description).toContain("MAL");
    expect(providers.description).not.toContain("anime_mappings");
    const malId = markersPath.get.parameters.find((item: { name: string }) => item.name === "mal_id");
    expect(malId).toMatchObject({ in: "query", schema: { type: "integer" } });
    expect(malId.description).toContain("маппинг");
    expect(malId.description).not.toContain("кэш");
    const malEpisode = markersPath.get.parameters.find((item: { name: string }) => item.name === "mal_episode");
    expect(malEpisode).toMatchObject({ in: "query", schema: { type: "integer" } });
    expect(malEpisode.description).not.toContain("anime_mappings");
    const example = responseExample(markersPath.get);
    expect(example.meta.providers).toEqual({ theintrodb: "done", introdb_app: "done", aniskip: "done", skipdb: "done" });
    expect(example.meta.sources.credits).toBe("aniskip");
    expect(example.meta.partial).toBe(false);
    const duration = markersPath.get.parameters.find((item: { name: string }) => item.name === "duration_ms");
    expect(duration).toMatchObject({ in: "query", schema: { type: "integer" } });
    expect(example.meta.noRecap).toBe(true);
    expect(example.meta.status).toBe("found");
    expect(example.meta.retryAfter).toBeNull();
    expect(example.meta.updatedAt).toBe("2026-11-10T12:00:00.000Z");
    expect(example.providerData[0].retryAfter).toBeNull();
    expect(example.providerData[0].updatedAt).toBe("2026-11-10T12:00:00.000Z");
    expect(example.providerData).toHaveLength(4);
    expect(example.providerData.map((provider: { provider: string }) => provider.provider)).toEqual([
      "theintrodb", "introdb_app", "aniskip", "skipdb",
    ]);

    const batchPath = document.paths["/api/v1/tv/by/{source}/{id}/seasons/{season}/skip-markers"];
    expect(batchPath).toBeDefined();
    const refresh = batchPath.get.parameters.find((item: { name: string }) => item.name === "refresh");
    expect(refresh).toMatchObject({ in: "query" });
    expect(responseExample(batchPath.get).meta).toMatchObject({
      count: 1,
      requested: 24,
      truncated: true,
    });
  });

  it("documents the separate similar and recommendations semantics", async () => {
    const document = await GET().json();
    const similar = document.paths["/api/v1/titles/{type}/{id}/similar"].get;
    const recommendations = document.paths["/api/v1/titles/{type}/{id}/recommendations"].get;
    expect(similar.description).toContain("TMDB");
    expect(similar.description).toContain("локальный каталог");
    expect(similar.description).toContain("без повторов");
    expect(recommendations.description).toContain("TMDB");
    expect(recommendations.description).toContain("локальный каталог");
    expect(recommendations.description).toContain("без повторов");
    expect(responseExample(similar).meta).toMatchObject({
      count: 20,
      source: "tmdb+local",
      scoring: "tmdb-similar+local-score",
    });
    expect(responseExample(recommendations).meta).toMatchObject({
      count: 20,
      source: "tmdb+local",
      scoring: "tmdb-recommendations+local-score",
    });
  });

  it("documents include=credits for the batch endpoint", async () => {
    const document = await GET().json();
    const batch = document.paths["/api/v1/titles/batch"].post;
    const include = batch.parameters.find((item: { name: string }) => item.name === "include");
    expect(include).toMatchObject({ in: "query" });
    expect(include.description).toContain("credits");
    const example = responseExample(batch);
    expect(example.data[0].credits[0]).toMatchObject({
      name_en: "Edward Norton",
      profession: "actor",
      source: "tmdb",
    });
    expect(example.meta.included).toEqual(["credits"]);
  });

  it("publishes overview_ru and anime_mappings in seasons response in OpenAPI", async () => {
    const document = await GET().json();
    const seasonsPath = document.paths["/api/v1/tv/by/{source}/{id}/seasons"];
    expect(seasonsPath).toBeDefined();
    const seasonsExample = responseExample(seasonsPath.get);
    expect(seasonsExample.data[0].overview_ru).toBeDefined();
    expect(seasonsExample.data[0].overview_en).toBeDefined();
    expect(seasonsExample.data[0].kinopoisk_id).toBe(4535081);
    expect(seasonsExample.data[0].anime_mappings).toBeDefined();
    expect(seasonsExample.data[0].anime_mappings[0].mal_id).toBe(44074);
  });

  it("documents localized title responses", async () => {
    const document = await GET().json();
    const title = document.paths["/api/v1/titles/by/{source}/{id}"].get;
    expect(title.parameters).toEqual(expect.arrayContaining([
      expect.objectContaining({ name: "Accept-Language", in: "header" }),
      expect.objectContaining({ name: "lang", in: "query" }),
    ]));
    expect(title.responses["200"].headers.Vary).toMatchObject({
      schema: { type: "string", enum: ["Accept-Language"] },
    });
    expect(document.info.description).toContain("Accept-Language");

    const suggest = document.paths["/api/v1/search/suggest"].get;
    expect(suggest.parameters.some((parameter: { name: string }) => parameter.name === "Accept-Language")).toBe(false);
  });

  it("documents stills separately from posters", async () => {
    const document = await GET().json();
    const title = document.paths["/api/v1/titles/by/{source}/{id}"].get;
    const images = responseExample(title).data.images;
    expect(images.stills[0]).toMatchObject({
      url: expect.stringContaining("kinopoisk-image"),
      previewUrl: expect.stringContaining("/300x"),
    });
    expect(images.posters).not.toContain(images.stills[0].url);
    expect(title.description).toContain("images.stills");
    expect(images.posterW342).toContain("/w342/");
    expect(images.posterOriginal).toContain("/original/");
  });

  it("documents the conditional batch type", async () => {
    const document = await GET().json();
    const batch = document.paths["/api/v1/titles/batch"].post;
    const item = batch.requestBody.content["application/json"].schema.properties.items.items;
    expect(item.required).toEqual(["source", "id"]);
    expect(item.properties.type.description).toContain("source=tmdb");
    expect(item.properties.type.description).toContain("можно не передавать");
    expect(batch.description).toContain("обязательно только для source=tmdb");
  });

  it("documents full and compact views for supported endpoints", async () => {
    const document = await GET().json();
    const supported = endpoints.filter((endpoint) => endpoint.view);
    expect(supported.length).toBeGreaterThan(10);
    for (const endpoint of supported) {
      const operation = document.paths[endpoint.path][endpoint.method.toLowerCase()];
      const view = operation.parameters.find((parameter: { name: string }) => parameter.name === "view");
      expect(view, endpoint.id).toMatchObject({ in: "query", schema: { type: "string", enum: ["full", "compact"] } });
      expect(operation.responses["200"].content["application/json"].examples.default, endpoint.id).toBeDefined();
      expect(operation.responses["200"].content["application/json"].examples.compact.value.meta.view, endpoint.id).toBe("compact");
    }
    const collections = document.paths["/api/v1/collections/{collection}"].get;
    expect(collections.parameters.some((parameter: { name: string }) => parameter.name === "view")).toBe(true);
    expect(compactExample(collections).data[0].description).toBeUndefined();

    expect(document.info.description).toContain("view=compact");
    const list = document.paths["/api/v1/titles"].get;
    const compactList = compactExample(list);
    expect(compactList.data[0]).not.toHaveProperty("description");
    expect(compactList.data[0]).not.toHaveProperty("images.stills");
    expect(compactList.data[0].images.stills).toBeUndefined();
    expect(compactList.data[0].ratings.primary).toBeTruthy();
    expect(compactList.data[0].countries).toEqual(responseExample(list).data[0].countries);

    const seasons = document.paths["/api/v1/tv/by/{source}/{id}/seasons"].get;
    const compactSeason = compactExample(seasons).data[0];
    expect(compactSeason).not.toHaveProperty("overview_ru");
    expect(compactSeason.anime_mappings[0].scene_names).toBeUndefined();
    expect(compactSeason.kinopoisk_id).toBe(4535081);

    const markers = document.paths["/api/v1/tv/by/{source}/{id}/seasons/{season}/episodes/{episode}/skip-markers"].get;
    const compactMarkers = compactExample(markers);
    expect(compactMarkers.providerData).toBeUndefined();
    expect(compactMarkers.variants).toBeUndefined();
    expect(compactMarkers.data).toEqual(responseExample(markers).data);
    expect(compactMarkers.meta.view).toBe("compact");
  });

  it("documents Kinopoisk collections", async () => {
    const document = await GET().json();
    const endpoint = document.paths["/api/v1/collections/{collection}"].get;
    expect(endpoint).toBeDefined();
    const parameter = endpoint.parameters.find((item: { name: string }) => item.name === "collection");
    expect(parameter).toMatchObject({ in: "path", required: true });
    const example = responseExample(endpoint);
    expect(example.data[0].id).toMatchObject({ kinopoisk: 301, tmdb: 603 });
    expect(example.meta.collection).toBe("top250-movies");
  });

  it("documents TMDB collections and dynamic lists without implementation details", async () => {
    const document = await GET().json();
    const collection = document.paths["/api/v1/collections/{source}/{id}"].get;
    const lists = document.paths["/api/v1/collections/tmdb/lists/{list}"].get;
    expect(collection).toBeDefined();
    expect(lists).toBeDefined();
    expect(collection.parameters.find((item: { name: string }) => item.name === "source")).toMatchObject({
      in: "path", required: true,
    });
    expect(collection.parameters.find((item: { name: string }) => item.name === "id")).toMatchObject({
      in: "path", required: true,
    });
    expect(collection.parameters.find((item: { name: string }) => item.name === "type")).toMatchObject({
      in: "query",
      "x-required-when": "source=tmdb",
    });
    expect(lists.parameters.find((item: { name: string }) => item.name === "list")).toMatchObject({
      in: "path", required: true, schema: { type: "string" },
    });
    for (const operation of [collection, lists]) {
      expect(operation.description).not.toContain("kp_collections");
      expect(operation.description).not.toContain("api_response_cache");
      expect(operation.description).not.toContain("catalog-sync");
      expect(operation.parameters.some((item: { name: string }) => item.name === "lang")).toBe(true);
    }
    expect(lists.parameters.some((item: { name: string }) => item.name === "page")).toBe(true);
    expect(responseExample(lists).meta.collection).toBe("trending-all-day");
    expect(compactExample(collection).data[0].description).toBeUndefined();
  });

  it("documents the current catalog filters and changes ids", async () => {
    const document = await GET().json();
    const titles = document.paths["/api/v1/titles"].get;
    const country = titles.parameters.find((parameter: { name: string }) => parameter.name === "country");
    expect(country.description).toContain("ISO");
    expect(titles.parameters).toEqual(expect.arrayContaining([
      expect.objectContaining({ name: "minVotes", in: "query" }),
    ]));
    const changes = document.paths["/api/v1/changes"].get;
    expect(responseExample(changes).data[0].id.kinopoisk).toBe(1234567);
  });

  it("documents localization on every localized endpoint", async () => {
    const document = await GET().json();
    for (const id of localizedEndpointIds) {
      const endpoint = endpoints.find((item) => item.id === id);
      expect(endpoint, id).toBeDefined();
      const operation = document.paths[endpoint!.path][endpoint!.method.toLowerCase()];
      expect(operation.parameters, id).toEqual(expect.arrayContaining([
        expect.objectContaining({ name: "Accept-Language", in: "header" }),
        expect.objectContaining({ name: "lang", in: "query" }),
      ]));
      expect(operation.responses["200"].headers.Vary, id).toBeDefined();
    }
  });

  it("publishes rating and votes in search/suggest response in OpenAPI with optional security", async () => {
    const document = await GET().json();
    const suggestPath = document.paths["/api/v1/search/suggest"];
    expect(suggestPath).toBeDefined();
    expect(suggestPath.get.security).toEqual([{ bearerAuth: [] }, { apiKeyAuth: [] }, {}]);
    expect(suggestPath.get.responses["401"]).toBeUndefined();
    expect(suggestPath.get.responses["429"].description).toContain("8 requests per second per IP");

    const example = responseExample(suggestPath.get);
    expect(example.data[0].rating).toBe(8.5);
    expect(example.data[0].votes).toBe(3031704);
  });

  it("documents rich Kinopoisk endpoints and one-shot include blocks", async () => {
    const document = await GET().json();
    for (const family of ["facts", "awards", "box-office", "premieres", "relations", "videos", "staff"]) {
      expect(document.paths[`/api/v1/titles/by/{source}/{id}/${family}`], family).toBeDefined();
    }
    const byFacts = document.paths["/api/v1/titles/by/{source}/{id}/facts"].get;
    expect(byFacts.parameters.map((item: { name: string; in: string }) => `${item.in}:${item.name}`)).toEqual([
      "path:source",
      "path:id",
      "query:type",
    ]);
    const factsType = byFacts.parameters.find((item: { name: string }) => item.name === "type");
    expect(factsType.required).toBe(false);
    expect(factsType["x-required-when"]).toBe("source=tmdb");
    const byRelations = document.paths["/api/v1/titles/by/{source}/{id}/relations"].get;
    expect(byRelations.parameters.map((item: { name: string }) => item.name)).toEqual([
      "source",
      "id",
      "type",
      "relation_type",
      "limit",
    ]);
    const title = document.paths["/api/v1/titles/by/{source}/{id}"].get;
    const include = title.parameters.find((item: { name: string }) => item.name === "include");
    for (const value of ["facts", "awards", "premieres", "relations", "videos", "staff"]) {
      expect(include.description, value).toContain(value);
    }
    const titleExample = responseExample(title);
    expect(titleExample.data.economics.sources.boxOffice).toBe("kinopoisk");
    expect(titleExample.data.premieres.physical).toBeNull();
    expect(titleExample.data.premieres.sources.world).toBe("kinopoisk");
    const facts = responseExample(document.paths["/api/v1/titles/by/{source}/{id}/facts"].get);
    expect(facts.data[0]).toMatchObject({ type: "FACT", spoiler: false });
    expect(facts.meta.count).toBe(36);
    const awards = responseExample(document.paths["/api/v1/titles/by/{source}/{id}/awards"].get);
    expect(awards.data[0]).toMatchObject({ name: "Оскар", win: true });
    expect(awards.meta.wins).toBe(4);
    const boxOffice = responseExample(document.paths["/api/v1/titles/by/{source}/{id}/box-office"].get);
    expect(boxOffice.meta).toMatchObject({ budget: 160000000, revenue: 839786473, currency: "USD", source: "kinopoisk" });
    const premieres = responseExample(document.paths["/api/v1/titles/by/{source}/{id}/premieres"].get);
    expect(premieres.data.world).toBe("2010-07-08");
    expect(premieres.data.physical).toBeNull();
    expect(premieres.data.sources.world).toBe("kinopoisk");
    expect(premieres.data.distributors[0].name).toContain("Юниверсал");
    const relations = responseExample(document.paths["/api/v1/titles/by/{source}/{id}/relations"].get);
    expect(relations.meta.counts.SEQUEL).toBe(3);
    expect(relations.data[0]).toMatchObject({ tmdbId: 604, imdbId: "tt0234215" });
    const credits = responseExample(document.paths["/api/v1/titles/by/{source}/{id}/credits"].get);
    expect(credits.data[0]).toMatchObject({ source: "tmdb", birth_date: "1969-08-18" });
    const staff = responseExample(document.paths["/api/v1/titles/by/{source}/{id}/staff"].get);
    expect(staff.data[1]).toMatchObject({ staffId: null, tmdbId: 287, source: "tmdb" });
  });

  it("documents rich scalar fields in the title example", async () => {
    const document = await GET().json();
    const example = responseExample(document.paths["/api/v1/titles/by/{source}/{id}"].get);
    expect(example.data.release).toMatchObject({
      ageRatingKinopoisk: "18+",
      mpaa: "R",
      hasImax: false,
      has3D: false,
      completed: true,
    });
    expect(example.data.ratings.rfCritics).toEqual({ value: 8.1, votes: 21 });
    expect(example.data.ratings.goodReview).toEqual({ value: 85, votes: 1344, scale: 100 });
    expect(example.data.ratings.reviewsCount).toBe(1692);
  });
});
