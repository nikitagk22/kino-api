import { describe, expect, it } from "vitest";
import { buildRecommendationQuery } from "../lib/recommendation-query";

describe("buildRecommendationQuery", () => {
  const sql = buildRecommendationQuery("i.id, i.media_type");

  it("keeps candidate CTEs narrow instead of materializing the wide items row", () => {
    expect(sql).not.toMatch(/SELECT\s+c\.\*/i);
    expect(sql).not.toContain("recommendation_features f JOIN titles c");
  });

  it("uses the narrow recommendation_features GIN index for genre candidates", () => {
    expect(sql).toContain("AND f.genres && COALESCE(t.genres, ARRAY[]::text[])");
    expect(sql).toContain("ORDER BY (f.media_type=t.media_type) DESC, f.popularity_score DESC");
  });

  it("constrains popular candidates by media type for the type+popularity index", () => {
    expect(sql).toContain("WHERE c.tmdb_status='done' AND c.media_type=t.media_type\n         AND c.media_type=$2");
  });

  it("aggregates people overlap into normal rows joined by id and media type", () => {
    expect(sql).toContain("people_overlap AS NOT MATERIALIZED");
    expect(sql).toContain("SELECT mc.movie_id, mc.media_type,");
    expect(sql).toContain("count(*) FILTER (WHERE mc.profession='director')::int AS director_overlap");
    expect(sql).toContain("count(*) FILTER (WHERE mc.profession='actor')::int AS actor_overlap");
    expect(sql).toContain("LEFT JOIN people_overlap po ON po.movie_id=c.id AND po.media_type=c.media_type");
    expect(sql).toContain("COALESCE(po.director_overlap,0) director_overlap");
    expect(sql).toContain("COALESCE(po.actor_overlap,0) actor_overlap");
    expect(sql).not.toContain("jsonb_object_agg");
    expect(sql).not.toContain("map->>");
    expect(sql).not.toContain("CROSS JOIN people_overlap po");
  });

  it("reads the packed person cache ids", () => {
    expect(sql).toContain("unnest(pc.payload_ids)");
  });

  it("keeps recommendation people to the top 20 per profession", () => {
    expect(sql).toContain("PARTITION BY mc.profession");
    expect(sql).toContain("WHERE position <= 20");
  });

  it("supports an external candidate id filter for TMDB links", () => {
    expect(sql).toContain("external_candidates AS MATERIALIZED");
    expect(sql).toContain("SELECT unnest($4::bigint[]) AS id, $2::text AS media_type");
    expect(sql).toContain("cardinality($4::bigint[]) = 0 OR c.id = ANY($4::bigint[])");
    expect(sql).toContain("cardinality($4::bigint[]) = 0 OR f.title_id = ANY($4::bigint[])");
    expect(sql).toContain("cardinality($4::bigint[]) = 0 OR abs(item)::integer = ANY($4::bigint[])");
  });

  it("injects the requested title columns", () => {
    expect(sql).toContain("SELECT i.id, i.media_type, r.recommendation_score FROM ranked r");
  });
});
