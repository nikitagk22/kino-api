import { query } from "./db";
import {
  emptySkipFlags,
  hasAnyMarker,
  validateSkipSegment,
  type NormalizedSkipMarkers,
  type SkipProviderEntry,
  type SkipSegment,
  type SkipVariant,
} from "./skip-markers";

interface DumpRow {
  skip_type: string;
  votes: number;
  start_time: number;
  end_time: number | null;
  episode_length: number | null;
  submit_date: Date | null;
  fetched_at: Date;
}

const SEGMENT_MAP: Record<string, SkipSegment | null> = {
  op: "intro",
  "mixed-op": "intro",
  ed: "credits",
  "mixed-ed": "credits",
  recap: "recap",
};

const FIELDS: Record<SkipSegment, [keyof NormalizedSkipMarkers, keyof NormalizedSkipMarkers]> = {
  intro: ["introStart", "introEnd"],
  recap: ["recapStart", "recapEnd"],
  credits: ["creditsStart", "creditsEnd"],
  preview: ["previewStart", "previewEnd"],
};

/**
 * Reads the local AniSkip dump with the same rule as the upstream API:
 * votes > -2, ORDER BY votes DESC, take the first row of each type, and
 * episode_length within ±20 s when a duration is supplied.
 */
export async function readAniSkipDump(
  malId: number,
  episode: number,
  durationMs?: number | null,
): Promise<SkipProviderEntry | null> {
  const lengthSec = typeof durationMs === "number" && durationMs > 0 ? durationMs / 1000 : 0;
  const result = await query<DumpRow>(
    `WITH top AS (
       SELECT skip_type, votes, start_time, end_time, episode_length, submit_date, fetched_at
       FROM aniskip_segments
       WHERE anime_id = $1
         AND episode_number = $2
         AND votes > -2
         AND ($3::real = 0 OR ABS(episode_length - $3::real) <= 20)
       ORDER BY votes DESC, submit_date DESC NULLS LAST, start_time
       LIMIT 10
     ), ranked AS (
       SELECT skip_type, votes, start_time, end_time, episode_length, submit_date, fetched_at,
              ROW_NUMBER() OVER (
                PARTITION BY skip_type
                ORDER BY votes DESC, submit_date DESC NULLS LAST, start_time
              ) AS rn
       FROM top
     )
     SELECT skip_type, votes, start_time, end_time, episode_length, submit_date, fetched_at
     FROM ranked WHERE rn = 1`,
    [malId, episode, lengthSec],
  );

  if (result.rows.length === 0) return null;

  const bySegment = new Map<SkipSegment, DumpRow>();
  for (const segment of ["intro", "recap", "credits", "preview"] as const) {
    const candidates = result.rows
      .filter((row) => SEGMENT_MAP[row.skip_type] === segment)
      .sort((left, right) => {
        const pure = (type: string) => type === "op" || type === "ed" ? 1 : 0;
        const pureDiff = pure(right.skip_type) - pure(left.skip_type);
        if (pureDiff !== 0) return pureDiff;
        if (left.votes !== right.votes) return right.votes - left.votes;
        return (right.submit_date?.getTime() ?? 0) - (left.submit_date?.getTime() ?? 0);
      });
    if (candidates[0]) bySegment.set(segment, candidates[0]);
  }
  if (bySegment.size === 0) return null;

  const variants: SkipVariant[] = [];
  const markers = {
    introStart: null,
    introEnd: null,
    recapStart: null,
    recapEnd: null,
    creditsStart: null,
    creditsEnd: null,
    previewStart: null,
    previewEnd: null,
  } as NormalizedSkipMarkers;

  let updatedAt: Date | null = null;
  for (const [segment, row] of bySegment) {
    if (!updatedAt || row.fetched_at > updatedAt) updatedAt = row.fetched_at;
    const rejected = validateSkipSegment(segment, row.start_time, row.end_time, durationMs);
    variants.push({
      segment,
      start: row.start_time,
      end: row.end_time,
      source: "aniskip",
      durationMs: durationMs ?? null,
      confidence: null,
      rejected,
      selected: false,
    });
  }

  for (const [segment, row] of bySegment) {
    const variant = variants.find((item) => item.segment === segment && !item.rejected);
    if (!variant) continue;
    const [startField, endField] = FIELDS[segment];
    markers[startField] = row.start_time;
    markers[endField] = row.end_time;
    variant.selected = true;
  }

  return {
    status: hasAnyMarker(markers) ? "done" : "not_found",
    markers: hasAnyMarker(markers) ? markers : null,
    updatedAt,
    variants,
    flags: emptySkipFlags(),
    durationMs: durationMs ?? null,
    retryAfter: null,
  };
}
