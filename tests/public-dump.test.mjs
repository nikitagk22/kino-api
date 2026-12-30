import { mkdtemp, mkdir, readFile, readlink, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import {
  DEFAULT_PUBLIC_TABLES,
  FORBIDDEN_PUBLIC_TABLES,
  PUBLIC_CHECK_CONSTRAINT_NAMES,
  PUBLIC_DATA_EXTRA_TABLES,
  PUBLIC_FUNCTION_NAMES,
  PUBLIC_TOC_OBJECTS,
  PUBLIC_TRIGGER_NAMES,
  buildManifest,
  catalogSyncStateBootstrapSql,
  ensureCatalogSyncState,
  filterToc,
  isDumpDue,
  localClock,
  missingPublicObjects,
  parsePublicTables,
  publishLocal,
  resolveCatalogSyncMetadata,
  validateCatalogSyncMetadata,
  verifyPublicSql,
  verifyPublicTocObjects,
} from "../scripts/public-dump.mjs";

function tocEntry(kind, schema, table, name) {
  return `1; 0 0 ${kind} ${schema} ${table} ${name} postgres`;
}

function completeToc() {
  return [
    "; header",
    "1; 1259 10 TABLE public titles postgres",
    "2; 0 0 TABLE DATA public titles postgres",
    "3; 2606 10 INDEX public idx_items_popularity postgres",
    "4; 2606 10 CONSTRAINT public titles titles_pkey postgres",
    "5; 2606 10 FK CONSTRAINT public seasons titles_fkey postgres",
    "6; 2604 10 DEFAULT public titles id postgres",
    "11; 1259 10 VIEW public mapping_conflicts postgres",
    "7; 2620 10 TRIGGER public titles trg_catalog_sync_capture postgres",
    "8; 1255 10 FUNCTION public capture_catalog_sync_change() postgres",
    "9; 0 0 ACL public TABLE titles postgres",
    "10; 0 0 COMMENT public TABLE titles postgres",
    "12; 1259 10 UNLOGGED TABLE public stg_imdb_akas postgres",
    "13; 0 0 UNLOGGED TABLE DATA public stg_imdb_akas postgres",
    "14; 2620 10 TRIGGER public titles trg_refresh_recommendation_features postgres",
    "15; 2620 10 TRIGGER public titles trg_set_recommendation_updated_at postgres",
    "16; 1255 10 FUNCTION public refresh_recommendation_features() postgres",
    "17; 1255 10 FUNCTION public set_recommendation_updated_at() postgres",
    "18; 1255 10 FUNCTION public acquire_provider_token(text, integer, double precision) postgres",
    "19; 1255 10 FUNCTION public reserve_provider_request(text, boolean, integer, integer) postgres",
    "20; 2606 10 CHECK CONSTRAINT public titles chk_imdb_id_format postgres",
    "21; 2606 10 CHECK CONSTRAINT public titles chk_kp_id_positive postgres",
    ...PUBLIC_FUNCTION_NAMES
      .filter((name) => ![
        "refresh_recommendation_features",
        "set_recommendation_updated_at",
        "acquire_provider_token",
        "reserve_provider_request",
        "capture_catalog_sync_change",
      ].includes(name))
      .map((name) => tocEntry("FUNCTION", "public", `${name}()`, "")),
    ...PUBLIC_TRIGGER_NAMES
      .filter((name) => ![
        "trg_refresh_recommendation_features",
        "trg_set_recommendation_updated_at",
        "trg_catalog_sync_capture",
      ].includes(name))
      .map((name) => tocEntry("TRIGGER", "public", "titles", name)),
    ...PUBLIC_CHECK_CONSTRAINT_NAMES
      .filter((name) => !["chk_imdb_id_format", "chk_kp_id_positive"].includes(name))
      .map((name) => tocEntry("CHECK CONSTRAINT", "public", "titles", name)),
  ].join("\n");
}

describe("public dump table selection", () => {
  it("contains the catalog and no technical tables", () => {
    const tables = new Set(DEFAULT_PUBLIC_TABLES);
    expect(tables.has("titles")).toBe(true);
    expect(tables.has("episodes")).toBe(true);
    expect(tables.has("cast_crew")).toBe(true);
    expect(tables.has("title_kp_rich")).toBe(true);
    for (const technical of FORBIDDEN_PUBLIC_TABLES) {
      expect(tables.has(technical)).toBe(false);
    }
    for (const extra of PUBLIC_DATA_EXTRA_TABLES) {
      expect(FORBIDDEN_PUBLIC_TABLES).not.toContain(extra);
    }
    expect(PUBLIC_DATA_EXTRA_TABLES).toEqual([
      "api_migrations",
      "catalog_stats",
      "recommendation_features",
    ]);
  });

  it("deduplicates overrides and rejects sensitive tables", () => {
    expect(parsePublicTables("titles, episodes,titles")).toEqual([
      "titles",
      "episodes",
    ]);
    expect(parsePublicTables("titles,api_migrations")).toEqual([
      "titles",
      "api_migrations",
    ]);
    expect(() => parsePublicTables("titles,users")).toThrow(/technical or sensitive/);
    expect(() => parsePublicTables("titles,user_api_keys")).toThrow(/technical or sensitive/);
    expect(() => parsePublicTables("titles,telegram_oidc_states")).toThrow(/technical or sensitive/);
    expect(() => parsePublicTables("titles,provider_token_buckets")).toThrow(/technical or sensitive/);
    expect(() => parsePublicTables("titles,stg_imdb_ratings")).toThrow(/technical or sensitive/);
    expect(() => parsePublicTables("titles;drop table users")).toThrow(/invalid/);
  });
});

describe("public dump TOC filter", () => {
  const toc = completeToc();

  it("keeps table data, indexes, keys and defaults", () => {
    const filtered = filterToc(toc);
    expect(filtered).toContain("TABLE public titles");
    expect(filtered).toContain("TABLE DATA public titles");
    expect(filtered).toContain("INDEX public idx_items_popularity");
    expect(filtered).toContain("CONSTRAINT public titles titles_pkey");
    expect(filtered).toContain("FK CONSTRAINT public seasons");
    expect(filtered).toContain("DEFAULT public titles");
    expect(filtered).toContain("VIEW public mapping_conflicts");
    expect(filtered).toContain("UNLOGGED TABLE public stg_imdb_akas");
    expect(filtered).toContain("UNLOGGED TABLE DATA public stg_imdb_akas");
    expect(filtered).toContain("CHECK CONSTRAINT public titles chk_imdb_id_format");
  });

  it("drops triggers, functions, ACLs and comments without allowlist", () => {
    const filtered = filterToc(toc);
    expect(filtered).not.toContain("TRIGGER");
    expect(filtered).not.toContain("FUNCTION");
    expect(filtered).not.toContain("ACL");
    expect(filtered).not.toContain("COMMENT");
  });

  it("keeps governed runtime, quota, integrity and catalog-sync objects", () => {
    const filtered = filterToc(toc, PUBLIC_TOC_OBJECTS);
    for (const name of PUBLIC_FUNCTION_NAMES) {
      expect(filtered).toContain(`FUNCTION public ${name}`);
    }
    for (const name of PUBLIC_TRIGGER_NAMES) {
      expect(filtered).toContain(name);
    }
    for (const name of PUBLIC_CHECK_CONSTRAINT_NAMES) {
      expect(filtered).toContain(`CHECK CONSTRAINT public titles ${name}`);
    }
    expect(filtered).toContain("trg_refresh_recommendation_features");
    expect(filtered).toContain("trg_set_recommendation_updated_at");
    expect(filtered).toContain("acquire_provider_token");
    expect(filtered).toContain("reserve_provider_request");
    expect(filtered).toContain("record_provider_response");
    expect(filtered).toContain("record_provider_media_response");
    expect(filtered).toContain("trg_normalize_imdb_rating");
    expect(filtered).toContain("trg_prevent_duplicate_external_ids");
    expect(filtered).toContain("trg_set_is_fully_scanned");
    expect(filtered).toContain("trg_catalog_sync_capture");
    expect(filtered).toContain("trg_catalog_sync_block_truncate");
    expect(filtered).toContain("capture_catalog_sync_change");
    expect(filtered).toContain("install_catalog_sync_triggers");
    expect(filtered).toContain("block_catalog_sync_truncate");
    expect(missingPublicObjects(filtered, PUBLIC_TOC_OBJECTS)).toEqual([]);
  });

  it("drops objects outside the allowlist", () => {
    const extra = `${toc}\n${tocEntry("FUNCTION", "public", "unknown_runtime_fn()", "")}\n`
      + `${tocEntry("TRIGGER", "public", "titles", "trg_unknown")}\n`;
    const filtered = filterToc(extra, PUBLIC_TOC_OBJECTS);
    expect(filtered).not.toContain("unknown_runtime_fn");
    expect(filtered).not.toContain("trg_unknown");
  });

  it("fails closed when required runtime objects are absent", () => {
    expect(() => verifyPublicTocObjects("", PUBLIC_TOC_OBJECTS)).toThrow(/missing required objects/);
    const filtered = filterToc(toc);
    const missing = missingPublicObjects(filtered, PUBLIC_TOC_OBJECTS);
    expect(missing).toContain("function refresh_recommendation_features");
    expect(missing).toContain("function acquire_provider_token");
    expect(missing).toContain("trigger trg_normalize_imdb_rating");
  });

  it("accepts pg_dump 17 TOC where CHECK constraints are inline in CREATE TABLE", () => {
    const withoutConstraintEntries = completeToc()
      .split("\n")
      .filter((line) => !line.includes("CHECK CONSTRAINT"))
      .join("\n");
    expect(() => verifyPublicTocObjects(
      filterToc(withoutConstraintEntries, PUBLIC_TOC_OBJECTS),
      PUBLIC_TOC_OBJECTS,
    )).not.toThrow();
  });

  it("fails when quota or catalog-sync functions are removed from a dump", () => {
    const withoutQuota = completeToc().replace(/^.*acquire_provider_token.*$/m, "");
    expect(() => verifyPublicTocObjects(withoutQuota, PUBLIC_TOC_OBJECTS))
      .toThrow(/acquire_provider_token/);
    const withoutCapture = completeToc().replace(/^.*capture_catalog_sync_change.*$/m, "");
    expect(() => verifyPublicTocObjects(withoutCapture, PUBLIC_TOC_OBJECTS))
      .toThrow(/capture_catalog_sync_change/);
  });
});

describe("public dump SQL guard", () => {
  it("rejects technical tables and internal objects", async () => {
    const dir = await mkdtemp(join(tmpdir(), "public-dump-test-"));
    try {
      const safe = join(dir, "safe.sql");
      await writeFile(safe, [
        "CREATE TABLE public.users (id integer);",
        "CREATE TABLE public.titles (id integer);",
        "COPY public.titles (id) FROM stdin;",
      ].join("\n"));
      await expect(
        verifyPublicSql(safe, ["titles"], ["users", "titles"]),
      ).resolves.toBeUndefined();

      const leaked = join(dir, "leaked.sql");
      await writeFile(leaked, "COPY public.users (id) FROM stdin;\n");
      await expect(verifyPublicSql(leaked, ["titles"])).rejects.toThrow(/non-public table/);

      const trigger = join(dir, "trigger.sql");
      await writeFile(trigger, "CREATE TRIGGER trg_unknown AFTER INSERT ON public.titles FOR EACH ROW EXECUTE FUNCTION x();\n");
      await expect(verifyPublicSql(trigger, ["titles"])).rejects.toThrow(/internal object/);

      const quotaFunction = join(dir, "quota.sql");
      await writeFile(quotaFunction, [
        "CREATE FUNCTION public.acquire_provider_token(a text) RETURNS double precision LANGUAGE plpgsql AS $$ BEGIN RETURN 0; END; $$;",
        "CREATE FUNCTION public.unknown_runtime_fn() RETURNS void LANGUAGE sql AS $$ SELECT 1; $$;",
      ].join("\n"));
      await expect(
        verifyPublicSql(quotaFunction, ["titles"], ["titles"], PUBLIC_TOC_OBJECTS),
      ).rejects.toThrow(/internal object/);
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  });

  it("accepts governed runtime objects and requires all of them in SQL", async () => {
    const dir = await mkdtemp(join(tmpdir(), "public-dump-test-"));
    try {
      const fullSql = join(dir, "full.sql");
      const lines = [
        "CREATE TABLE public.titles (id integer);",
        "COPY public.titles (id) FROM stdin;",
        ...PUBLIC_FUNCTION_NAMES.map(
          (name) => `CREATE FUNCTION public.${name}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END; $$;`,
        ),
        ...PUBLIC_TRIGGER_NAMES.map(
          (name) => `CREATE TRIGGER ${name} AFTER INSERT ON public.titles FOR EACH ROW EXECUTE FUNCTION public.${PUBLIC_FUNCTION_NAMES[0]}();`,
        ),
        ...PUBLIC_CHECK_CONSTRAINT_NAMES.map(
          (name) => `ALTER TABLE ONLY public.titles ADD CONSTRAINT ${name} CHECK (id > 0) NOT VALID;`,
        ),
      ];
      await writeFile(fullSql, lines.join("\n"));
      await expect(
        verifyPublicSql(fullSql, ["titles"], ["titles"], PUBLIC_TOC_OBJECTS),
      ).resolves.toBeUndefined();

      const missingQuota = join(dir, "missing-quota.sql");
      await writeFile(missingQuota, lines.filter((line) => !line.includes("acquire_provider_token")).join("\n"));
      await expect(
        verifyPublicSql(missingQuota, ["titles"], ["titles"], PUBLIC_TOC_OBJECTS),
      ).rejects.toThrow(/acquire_provider_token/);

      const missingConstraint = join(dir, "missing-constraint.sql");
      await writeFile(missingConstraint, lines.filter((line) => !line.includes("chk_imdb_id_format")).join("\n"));
      await expect(
        verifyPublicSql(missingConstraint, ["titles"], ["titles"], PUBLIC_TOC_OBJECTS),
      ).rejects.toThrow(/chk_imdb_id_format/);
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  });

  it("accepts inline CHECK constraints from pg_dump 17 and rejects missing ones", async () => {
    const dir = await mkdtemp(join(tmpdir(), "public-dump-test-"));
    try {
      const lines = [
        "CREATE TABLE public.titles (",
        "  id integer,",
        ...PUBLIC_CHECK_CONSTRAINT_NAMES.map(
          (name) => `  CONSTRAINT ${name} CHECK (id > 0),`,
        ),
        "  PRIMARY KEY (id)",
        ");",
        ...PUBLIC_FUNCTION_NAMES.map(
          (name) => `CREATE FUNCTION public.${name}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END; $$;`,
        ),
        ...PUBLIC_TRIGGER_NAMES.map(
          (name) => `CREATE TRIGGER ${name} AFTER INSERT ON public.titles FOR EACH ROW EXECUTE FUNCTION public.${PUBLIC_FUNCTION_NAMES[0]}();`,
        ),
      ];
      const inlineSql = join(dir, "inline.sql");
      await writeFile(inlineSql, lines.join("\n"));
      await expect(
        verifyPublicSql(inlineSql, ["titles"], ["titles"], PUBLIC_TOC_OBJECTS),
      ).resolves.toBeUndefined();

      const missingInline = join(dir, "inline-missing.sql");
      await writeFile(missingInline, lines.filter((line) => !line.includes("chk_imdb_id_format")).join("\n"));
      await expect(
        verifyPublicSql(missingInline, ["titles"], ["titles"], PUBLIC_TOC_OBJECTS),
      ).rejects.toThrow(/chk_imdb_id_format/);
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  });
});

describe("public dump manifest and schedule", () => {
  const sourceId = "11111111-1111-1111-1111-111111111111";

  it("uses applied source_id/base_seq over an unrelated target state", () => {
    const metadata = resolveCatalogSyncMetadata({
      state: { source_id: "22222222-2222-2222-2222-222222222222", last_export_seq: 99 },
      applied: [
        { source_id: sourceId, export_seq: 40 },
        { source_id: sourceId, export_seq: 42 },
      ],
      snapshotAt: "2026-12-10T08:00:00.000Z",
    });
    expect(metadata).toEqual({
      source_id: sourceId,
      base_seq: 42,
      base_date: "2026-12-10T08:00:00.000Z",
    });
  });

  it("uses state source_id and agrees base_seq on the source host", () => {
    const metadata = resolveCatalogSyncMetadata({
      state: { source_id: sourceId, last_export_seq: 42 },
      applied: [{ source_id: sourceId, export_seq: 40 }],
      snapshotAt: "2026-12-10T08:00:00.000Z",
    });
    expect(metadata.source_id).toBe(sourceId);
    expect(metadata.base_seq).toBe(42);
    const stateOnly = resolveCatalogSyncMetadata({
      state: { source_id: sourceId, last_export_seq: 7 },
      applied: [],
      snapshotAt: "2026-12-10T08:00:00.000Z",
    });
    expect(stateOnly.source_id).toBe(sourceId);
    expect(stateOnly.base_seq).toBe(7);
  });

  it("rejects conflicting applied source_id values and missing metadata", () => {
    expect(() => resolveCatalogSyncMetadata({
      state: null,
      applied: [
        { source_id: sourceId, export_seq: 1 },
        { source_id: "33333333-3333-3333-3333-333333333333", export_seq: 2 },
      ],
      snapshotAt: "2026-12-10T08:00:00.000Z",
    })).toThrow(/multiple source_id/);
    expect(() => resolveCatalogSyncMetadata({
      state: null,
      applied: [],
      snapshotAt: "2026-12-10T08:00:00.000Z",
    })).toThrow(/no singleton row/);
  });

  it("validates catalog_sync manifest metadata", () => {
    expect(() => validateCatalogSyncMetadata({
      source_id: "", base_seq: 1, base_date: "2026-12-10T08:00:00.000Z",
    }, "2026-12-10T09:00:00.000Z")).toThrow(/source_id/);
    expect(() => validateCatalogSyncMetadata({
      source_id: sourceId, base_seq: -1, base_date: "2026-12-10T08:00:00.000Z",
    }, "2026-12-10T09:00:00.000Z")).toThrow(/base_seq/);
    expect(() => validateCatalogSyncMetadata({
      source_id: sourceId, base_seq: 1, base_date: "2026-12-10T10:00:00.000Z",
    }, "2026-12-10T09:00:00.000Z")).toThrow(/cannot be later/);
    expect(validateCatalogSyncMetadata({
      source_id: sourceId, base_seq: 1, base_date: "2026-12-10T08:00:00.000Z",
    }, "2026-12-10T09:00:00.000Z")).toBeTruthy();
  });

  it("builds a manifest with checksum and public URLs", () => {
    const manifest = buildManifest({
      file: "kino-catalog-public-20261210T080000Z.sql.gz",
      sha256: "abc123",
      bytes: 100,
      uncompressedBytes: 500,
      tables: ["titles"],
      dataTables: ["titles", "api_migrations", "catalog_stats"],
      schemaTables: ["titles", "users", "api_migrations", "catalog_stats"],
      catalogSync: { source_id: sourceId, base_seq: 5, base_date: "2026-12-10T08:00:00.000Z" },
      generatedAt: "2026-12-10T08:00:00.000Z",
      downloadUrl: "https://example.test/latest.sql.gz",
      manifestUrl: "https://example.test/manifest.json",
      updatesUrl: "https://example.test/updates",
      intervalDays: 14,
      schemaVersion: "127_drop_users_is_admin.sql",
      schemaColumns: 611,
      estimatedRows: { titles: 10 },
      databaseVersion: "16.14",
    });
    expect(manifest.version).toBe(1);
    expect(manifest.sha256).toBe("abc123");
    expect(manifest.download_url).toContain("kino-catalog-public-20261210T080000Z.sql.gz?v=abc123");
    expect(manifest.latest_url).toContain("latest.sql.gz");
    expect(manifest.attribution.tmdb).toContain("TMDB API");
    expect(manifest.tables).toEqual(["titles"]);
    expect(manifest.data_tables).toContain("api_migrations");
    expect(manifest.schema_tables).toContain("users");
    expect(manifest.catalog_sync.base_seq).toBe(5);
    expect(manifest.schema_columns).toBe(611);
    expect(manifest.updates_url).toContain("/updates");
    expect(manifest.excluded).toContain("user_api_keys");
    expect(manifest.excluded).not.toContain("api_migrations");
    expect(manifest.excluded).not.toContain("catalog_stats");
    expect(manifest.excluded).not.toContain("recommendation_features");
    expect(manifest).not.toHaveProperty("restore");
    expect(manifest).not.toHaveProperty("notes");
  });

  it("keeps base_date at snapshot time instead of dump completion time", () => {
    const snapshot = resolveCatalogSyncMetadata({
      state: { source_id: sourceId, last_export_seq: 2 },
      applied: [],
      snapshotAt: "2026-12-10T08:00:00.000Z",
    });
    const manifest = buildManifest({
      file: "kino-catalog-public-20261210T100000Z.sql.gz",
      sha256: "abc123",
      bytes: 100,
      uncompressedBytes: 500,
      tables: ["titles"],
      dataTables: ["titles"],
      schemaTables: ["titles"],
      catalogSync: snapshot,
      generatedAt: "2026-12-10T10:00:00.000Z",
      downloadUrl: "https://example.test/latest.sql.gz",
      manifestUrl: "https://example.test/manifest.json",
      updatesUrl: "https://example.test/updates",
      intervalDays: 14,
    });
    expect(manifest.catalog_sync.base_date).toBe("2026-12-10T08:00:00.000Z");
    expect(manifest.catalog_sync.base_date).not.toBe(manifest.generated_at);
  });

  it("embeds authoritative catalog sync metadata for the restored database", () => {
    const sql = catalogSyncStateBootstrapSql({
      source_id: sourceId,
      base_seq: 42,
      base_date: "2026-12-10T08:00:00.000Z",
    });
    expect(sql).toContain("INSERT INTO public.catalog_sync_state");
    expect(sql).toContain(`'${sourceId}'::uuid`);
    expect(sql).toContain(", 42, NOW())");
    expect(sql).toContain("ON CONFLICT (singleton) DO UPDATE");
    expect(sql).toContain("source_id = EXCLUDED.source_id");
    expect(sql).toContain("last_export_seq = EXCLUDED.last_export_seq");
    expect(() => catalogSyncStateBootstrapSql({
      source_id: "not-a-uuid",
      base_seq: 1,
      base_date: "2026-12-10T08:00:00.000Z",
    })).toThrow(/UUID/);
  });

  it("initializes a missing singleton catalog_sync_state row after restore", async () => {
    const queries = [];
    const client = {
      async query(sql) {
        queries.push(sql);
        return { rows: [] };
      },
    };
    await ensureCatalogSyncState(client);
    expect(queries).toHaveLength(1);
    expect(queries[0]).toContain("INSERT INTO catalog_sync_state (singleton)");
    expect(queries[0]).toContain("ON CONFLICT (singleton) DO NOTHING");
  });

  it("fails with a clear error when catalog_sync_state table is missing", async () => {
    const client = {
      async query() {
        const error = new Error("relation does not exist");
        error.code = "42P01";
        throw error;
      },
    };
    await expect(ensureCatalogSyncState(client)).rejects.toThrow(/migration 123/);
  });

  it("runs every 14 days and aligns to the local clock", () => {
    const clock = localClock(new Date("2026-12-10T08:00:00Z"), "Europe/Minsk");
    expect(isDumpDue(null, clock, 14)).toBe(true);
    expect(isDumpDue("2026-11-26", clock, 14)).toBe(true);
    expect(isDumpDue("2026-12-01", clock, 14)).toBe(false);
  });

  it("publishes locally with atomic latest symlink and retention", async () => {
    const root = await mkdtemp(join(tmpdir(), "public-dump-local-"));
    const work = join(root, "work");
    const output = join(root, "out");
    const staging = join(root, "staging");
    try {
      await mkdir(work, { recursive: true });
      const firstName = "kino-catalog-public-20261215T080000Z.sql.gz";
      await writeFile(join(work, "dump.sql.gz"), "first");
      await writeFile(join(work, "manifest.json"), '{"file":"first"}');
      await publishLocal(
        { remoteDir: output, remoteStaging: staging, retentionCount: 1 },
        join(work, "dump.sql.gz"),
        join(work, "manifest.json"),
        firstName,
      );
      expect(await readFile(join(output, "latest.sql.gz"), "utf8")).toBe("first");
      expect(await readlink(join(output, "latest.sql.gz"))).toBe(firstName);
      expect(await readFile(join(output, "manifest.json"), "utf8")).toBe('{"file":"first"}');

      const secondName = "kino-catalog-public-20261229T080000Z.sql.gz";
      await writeFile(join(work, "dump.sql.gz"), "second");
      await writeFile(join(work, "manifest.json"), '{"file":"second"}');
      await publishLocal(
        { remoteDir: output, remoteStaging: staging, retentionCount: 1 },
        join(work, "dump.sql.gz"),
        join(work, "manifest.json"),
        secondName,
      );
      expect(await readFile(join(output, secondName), "utf8")).toBe("second");
      await expect(readFile(join(output, firstName), "utf8")).rejects.toThrow();
    } finally {
      await rm(root, { recursive: true, force: true });
    }
  });
});
