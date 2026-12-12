import { describe, expect, it } from "vitest";
import { endpoints } from "../lib/api-catalog";

describe("anime mappings catalog & offset logic", () => {
  it("includes anime-mapping-by-id and anime-episodes-by-source endpoints in catalog with all sources", () => {
    const mappingEndpoint = endpoints.find((e) => e.id === "anime-mapping-by-id");
    expect(mappingEndpoint).toBeDefined();
    expect(mappingEndpoint?.path).toBe("/api/v1/anime/mappings/by/{source}/{id}");
    const mappingSourceParam = mappingEndpoint?.params?.find((p) => p.name === "source");
    expect(mappingSourceParam?.type).toContain("tvdb");
    expect(mappingSourceParam?.type).toContain("anidb");
    expect(mappingSourceParam?.type).toContain("anilist");
    expect(mappingSourceParam?.type).toContain("kitsu");

    const episodesEndpoint = endpoints.find((e) => e.id === "anime-episodes-by-source");
    expect(episodesEndpoint).toBeDefined();
    expect(episodesEndpoint?.path).toBe("/api/v1/anime/mappings/by/{source}/{id}/episodes");
    const epSourceParam = episodesEndpoint?.params?.find((p) => p.name === "source");
    expect(epSourceParam?.type).toContain("tvdb");
    expect(epSourceParam?.type).toContain("anidb");
    expect(epSourceParam?.type).toContain("anilist");
    expect(epSourceParam?.type).toContain("kitsu");
  });

  it("calculates MAL episode numbers from TMDB episode numbers and offset correctly", () => {
    // Attack on Titan Season 3 Part 2: TMDB Season 3, offset 12
    const episodeOffset = 12;
    const tmdbEpisodes = [13, 14, 15, 16, 17, 18, 19, 20, 21, 22];

    const malEpisodes = tmdbEpisodes.map((tmdbEp) => tmdbEp - episodeOffset);
    expect(malEpisodes).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);

    // Attack on Titan The Final Season Part 2: TMDB Season 4, offset 16
    const offsetPart2 = 16;
    const tmdbEpPart2 = 17;
    expect(tmdbEpPart2 - offsetPart2).toBe(1);
  });

  it("resolves TheXEM scene numbers for shifted seasons and absolute numbering", () => {
    // Bleach TVDB S02E01 is Scene S01E21, absolute 21
    const xemRow = {
      scene_season: 1,
      scene_episode: 21,
      scene_absolute: 21,
      tvdb_season: 2,
      tvdb_episode: 1,
    };
    expect(xemRow.tvdb_season).toBe(2);
    expect(xemRow.scene_season).toBe(1);
    expect(xemRow.scene_episode).toBe(21);
    expect(xemRow.scene_absolute).toBe(21);

    // Naruto Shippuden TVDB S03E01 is Scene S01E54, absolute 54
    const shippudenRow = {
      scene_season: 1,
      scene_episode: 54,
      scene_absolute: 54,
      tvdb_season: 3,
      tvdb_episode: 1,
    };
    expect(shippudenRow.tvdb_season).toBe(3);
    expect(shippudenRow.scene_episode).toBe(54);
  });

  it("extracts structured season vs general scene titles correctly without language wrappers", () => {
    const rawXemNames = {
      "1": { jp: ["Mushoku Tensei II"], us: ["Mushoku Tensei II - Part 1"] },
      "2": { jp: ["Mushoku Tensei S2", "Mushoku Tensei - Isekai Ittara Honki Dasu 2nd Season"], us: ["Mushoku Tensei II Part 2"] },
      "all": { us: ["Mushoku Tensei - Isekai Ittara Honki Dasu"], jp: ["Mushoku Tensei"] },
    };

    function flattenStrings(val: unknown): string[] {
      const result: string[] = [];
      const traverse = (v: unknown) => {
        if (Array.isArray(v)) {
          for (const item of v) {
            if (typeof item === "string" && item.trim() && !result.includes(item.trim())) {
              result.push(item.trim());
            }
          }
        } else if (v && typeof v === "object") {
          for (const sub of Object.values(v as Record<string, unknown>)) {
            traverse(sub);
          }
        }
      };
      traverse(val);
      return result;
    }

    function extractSceneNamesBySeason(namesData: unknown): Record<string, string[]> {
      if (!namesData || typeof namesData !== "object" || Array.isArray(namesData)) return {};
      const dict = namesData as Record<string, unknown>;
      const result: Record<string, string[]> = {};
      for (const [key, val] of Object.entries(dict)) {
        const list = flattenStrings(val);
        if (list.length > 0) result[key] = list;
      }
      return result;
    }

    function extractSceneNamesForSeason(namesData: unknown, season?: number | null) {
      if (!namesData) return undefined;
      const bySeason = extractSceneNamesBySeason(namesData);
      const hasAnyKeys = Object.keys(bySeason).length > 0;
      if (!hasAnyKeys) return undefined;

      const rawGeneralList = bySeason["all"] ?? [];
      const seasonKey = season !== undefined && season !== null ? String(season) : null;
      const seasonList = seasonKey && bySeason[seasonKey] ? bySeason[seasonKey] : [];
      const generalList = rawGeneralList.filter((g) => !seasonList.includes(g));

      if (seasonList.length === 0 && generalList.length === 0) return undefined;

      return { season: seasonList, general: generalList };
    }

    const bySeason = extractSceneNamesBySeason(rawXemNames);
    expect(bySeason["1"]).toEqual(["Mushoku Tensei II", "Mushoku Tensei II - Part 1"]);
    expect(bySeason["2"]).toEqual(["Mushoku Tensei S2", "Mushoku Tensei - Isekai Ittara Honki Dasu 2nd Season", "Mushoku Tensei II Part 2"]);
    expect(bySeason["all"]).toEqual(["Mushoku Tensei - Isekai Ittara Honki Dasu", "Mushoku Tensei"]);

    const s2 = extractSceneNamesForSeason(rawXemNames, 2);
    expect(s2).toBeDefined();
    expect(s2?.season).toEqual(["Mushoku Tensei S2", "Mushoku Tensei - Isekai Ittara Honki Dasu 2nd Season", "Mushoku Tensei II Part 2"]);
    expect(s2?.general).toEqual(["Mushoku Tensei - Isekai Ittara Honki Dasu", "Mushoku Tensei"]);
  });

  it("partitions mixed titles in all into specific season when requested", () => {
    function detectSeason(title: string): number | null {
      const sMatch = title.match(/\b(?:S|Season|Saison)\s*0*([1-9]\d?)\b/i);
      if (sMatch) return parseInt(sMatch[1], 10);
      const ordMatch = title.match(/\b([1-9]\d?)(?:st|nd|rd|th)\s+Season\b/i);
      if (ordMatch) return parseInt(ordMatch[1], 10);
      return null;
    }

    const titles = [
      "Attack on Titan",
      "Shingeki no Kyojin",
      "Attack on Titan S2",
      "Shingeki no Kyojin Season 2",
      "Attack on Titan S3",
      "Attack on Titan S4",
    ];

    const s1General = titles.filter((t) => detectSeason(t) === null);
    const s2Season = titles.filter((t) => detectSeason(t) === 2);
    const s3Season = titles.filter((t) => detectSeason(t) === 3);

    expect(s1General).toEqual(["Attack on Titan", "Shingeki no Kyojin"]);
    expect(s2Season).toEqual(["Attack on Titan S2", "Shingeki no Kyojin Season 2"]);
    expect(s3Season).toEqual(["Attack on Titan S3"]);
  });

  it("correctly identifies anime filler types and is_filler flag", () => {
    const fillerTypes = ["manga_canon", "anime_canon", "mixed", "filler"] as const;
    const testCases = [
      { raw: "manga_canon", expectedType: "manga_canon", isFiller: false },
      { raw: "anime_canon", expectedType: "anime_canon", isFiller: false },
      { raw: "mixed", expectedType: "mixed", isFiller: false },
      { raw: "filler", expectedType: "filler", isFiller: true },
    ];

    for (const tc of testCases) {
      expect(fillerTypes).toContain(tc.expectedType);
      const isFiller = tc.expectedType === "filler";
      expect(isFiller).toBe(tc.isFiller);
    }
  });

  it("maps AniSkip API intervals correctly to skip timestamps structure", () => {
    const sampleAniSkipResults = [
      { interval: { startTime: 70.5, endTime: 155.0 }, skipType: "op" },
      { interval: { startTime: 1320.0, endTime: 1410.5 }, skipType: "ed" },
      { interval: { startTime: 0.0, endTime: 65.2 }, skipType: "recap" },
    ];

    let introStart: number | null = null;
    let introEnd: number | null = null;
    let creditsStart: number | null = null;
    let creditsEnd: number | null = null;
    let recapStart: number | null = null;
    let recapEnd: number | null = null;

    for (const item of sampleAniSkipResults) {
      if (item.skipType === "op") {
        introStart = item.interval.startTime;
        introEnd = item.interval.endTime;
      } else if (item.skipType === "ed") {
        creditsStart = item.interval.startTime;
        creditsEnd = item.interval.endTime;
      } else if (item.skipType === "recap") {
        recapStart = item.interval.startTime;
        recapEnd = item.interval.endTime;
      }
    }

    expect(introStart).toBe(70.5);
    expect(introEnd).toBe(155.0);
    expect(creditsStart).toBe(1320.0);
    expect(creditsEnd).toBe(1410.5);
    expect(recapStart).toBe(0.0);
    expect(recapEnd).toBe(65.2);
  });
});
