/**
 * Recommendation scoring SQL. Kept in a separate module so the query shape
 * can be regression-tested: the candidate CTEs are deliberately narrow and
 * expensive per-candidate joins must stay out of the wide items row.
 */
export function buildRecommendationQuery(titleColumns: string): string {
  return `WITH target AS MATERIALIZED (
       SELECT id, media_type, year, popularity,
         NULLIF(string_to_array(replace(COALESCE(genres_ru,''), ', ', ','), ','), ARRAY['']::text[]) genres,
         NULLIF(string_to_array(replace(COALESCE(countries_ru,''), ', ', ','), ','), ARRAY['']::text[]) countries
       FROM titles WHERE id=$1 AND media_type=$2
     ), target_people AS MATERIALIZED (
       -- Recommendations intentionally keep the historical top-20 window per
       -- profession.  The credits backfill stores more actors for display, but
       -- widening this set would change recommendation scores.
       SELECT person_id, profession FROM (
         SELECT mc.person_id, mc.profession,
           row_number() OVER (
             PARTITION BY mc.profession
             ORDER BY mc.order_index NULLS LAST, mc.person_id
           ) AS position
         FROM movie_cast mc WHERE mc.movie_id=$1 AND mc.media_type=$2
       ) ranked WHERE position <= 20
     ), popular_candidates AS MATERIALIZED (
       SELECT c.id, c.media_type
       FROM titles c CROSS JOIN target t
       WHERE c.tmdb_status='done' AND c.media_type=t.media_type
         AND c.media_type=$2
         AND NOT (c.id=$1 AND c.media_type=$2)
         AND (cardinality($4::bigint[]) = 0 OR c.id = ANY($4::bigint[]))
       ORDER BY c.popularity DESC NULLS LAST, c.id ASC LIMIT 2500
     ), genre_candidates AS MATERIALIZED (
       SELECT f.title_id AS id, f.media_type
       FROM recommendation_features f CROSS JOIN target t
       WHERE NOT (f.title_id=$1 AND f.media_type=$2)
         AND f.genres && COALESCE(t.genres, ARRAY[]::text[])
         AND (cardinality($4::bigint[]) = 0 OR f.title_id = ANY($4::bigint[]))
       ORDER BY (f.media_type=t.media_type) DESC, f.popularity_score DESC, f.title_id ASC
       LIMIT 5000
     ), people_candidates AS MATERIALIZED (
       SELECT DISTINCT abs(item)::integer id,
         CASE WHEN item < 0 THEN 'tv' ELSE 'movie' END media_type
       FROM recommendation_person_cache pc
       JOIN target_people tp ON tp.person_id=pc.person_id AND tp.profession=pc.profession
       CROSS JOIN LATERAL unnest(pc.payload_ids) item
       WHERE pc.expires_at > NOW()
         AND (cardinality($4::bigint[]) = 0 OR abs(item)::integer = ANY($4::bigint[]))
         AND NOT (abs(item)::integer=$1 AND CASE WHEN item < 0 THEN 'tv' ELSE 'movie' END=$2)
     ), external_candidates AS MATERIALIZED (
       SELECT unnest($4::bigint[]) AS id, $2::text AS media_type
       WHERE cardinality($4::bigint[]) > 0
     ), candidate_ids AS MATERIALIZED (
       SELECT DISTINCT id, media_type FROM (
         SELECT id, media_type FROM genre_candidates
         UNION ALL
         SELECT id, media_type FROM people_candidates
         UNION ALL
         SELECT id, media_type FROM popular_candidates
         UNION ALL
         SELECT id, media_type FROM external_candidates
       ) candidates
     ), people_overlap AS NOT MATERIALIZED (
       -- Inlined deliberately: a materialized CTE is estimated at one row,
       -- which makes the LEFT JOIN below rescan it once per candidate.
       SELECT mc.movie_id, mc.media_type,
         count(*) FILTER (WHERE mc.profession='director')::int AS director_overlap,
         count(*) FILTER (WHERE mc.profession='actor')::int AS actor_overlap
       FROM movie_cast mc
       JOIN target_people tp ON tp.person_id=mc.person_id AND tp.profession=mc.profession
       JOIN candidate_ids ci ON ci.id=mc.movie_id AND ci.media_type=mc.media_type
       GROUP BY mc.movie_id, mc.media_type
     ), base AS MATERIALIZED (
       SELECT c.id, c.media_type, c.year, c.popularity, c.release_date,
         t.year target_year, t.media_type target_type,
         cardinality(ARRAY(
           SELECT value FROM unnest(COALESCE(f.genres, ARRAY[]::text[])) value
           INTERSECT
           SELECT value FROM unnest(COALESCE(t.genres, ARRAY[]::text[])) value
         ))::int genre_overlap,
         cardinality(ARRAY(
           SELECT value FROM unnest(COALESCE(f.countries, ARRAY[]::text[])) value
           INTERSECT
           SELECT value FROM unnest(COALESCE(t.countries, ARRAY[]::text[])) value
         ))::int country_overlap,
         COALESCE(po.director_overlap,0) director_overlap,
         COALESCE(po.actor_overlap,0) actor_overlap,
         f.popularity_score popularity_score,
         f.quality_score rating_score
       FROM candidate_ids ci
       JOIN titles c ON c.id=ci.id AND c.media_type=ci.media_type AND c.tmdb_status='done'
       JOIN recommendation_features f ON f.title_id=c.id AND f.media_type=c.media_type
       CROSS JOIN target t
       LEFT JOIN people_overlap po ON po.movie_id=c.id AND po.media_type=c.media_type
     ), scored AS MATERIALIZED (
       SELECT b.id, b.media_type, b.year, b.popularity, b.release_date,
         b.genre_overlap, b.director_overlap, b.actor_overlap, b.rating_score,
         b.country_overlap, b.popularity_score, b.target_year, b.target_type,
         (28 * LEAST(1.0, b.genre_overlap / GREATEST(cardinality(COALESCE(t.genres, ARRAY[]::text[])),1)::numeric)
          + 25 * LEAST(1.0, b.director_overlap::numeric)
          + 18 * LEAST(1.0, b.actor_overlap / 3.0)
          + 20 * COALESCE(b.rating_score,0)
          + 4 * CASE WHEN b.media_type=b.target_type THEN 1 ELSE 0 END
          + 5 * CASE WHEN b.year IS NULL OR b.target_year IS NULL THEN 0 ELSE EXP(-ABS(b.year-b.target_year)::numeric/10) END
          + 3 * LEAST(1.0, b.country_overlap / 2.0)
          + 3 * b.popularity_score)::double precision recommendation_score
       FROM base b CROSS JOIN target t
     ), ranked AS (
       SELECT id, media_type, release_date, recommendation_score, popularity FROM scored
       ORDER BY (release_date > TO_CHAR(CURRENT_DATE, 'YYYY-MM-DD')) ASC,
         recommendation_score DESC, popularity DESC NULLS LAST, id ASC
       LIMIT $3
     )
     SELECT ${titleColumns}, r.recommendation_score FROM ranked r
     JOIN titles i ON i.id=r.id AND i.media_type=r.media_type
     WHERE NOT (r.id=$1 AND r.media_type=$2)
     ORDER BY (r.release_date > TO_CHAR(CURRENT_DATE, 'YYYY-MM-DD')) ASC,
       r.recommendation_score DESC, r.popularity DESC NULLS LAST, r.id ASC`;
}
