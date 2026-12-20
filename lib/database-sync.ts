import { timingSafeEqual } from "node:crypto";
import { NextRequest } from "next/server";
import type { PoolClient } from "pg";
import { withClient } from "./db";
import { isPlaceholderSecret } from "./secret-validation";

type Column = { name: string; data_type: string; is_identity: "YES" | "NO"; is_generated: string };
type TableMeta = { columns: Column[]; primaryKey: string[]; dependencies: string[] };
type SyncSchema = { tables: Record<string, TableMeta>; order: string[] };

export function syncAuthorized(request: NextRequest) {
  const expected = process.env.SYNC_API_KEY?.trim();
  const supplied = request.headers.get("x-sync-key")?.trim()
    ?? request.headers.get("authorization")?.replace(/^Bearer\s+/i, "").trim();
  if (!expected || isPlaceholderSecret(expected) || !supplied) return false;
  const left = Buffer.from(expected);
  const right = Buffer.from(supplied);
  return left.length === right.length && timingSafeEqual(left, right);
}

function quote(value: string) {
  return `"${value.replaceAll('"', '""')}"`;
}

// Technical and sensitive tables are never exposed through legacy sync, even
// if an operator lists them explicitly in SYNC_TABLES.
export const TECHNICAL_SYNC_TABLES: ReadonlySet<string> = new Set([
  "users", "user_api_keys", "user_sessions", "telegram_login_challenges",
  "auth_rate_limits", "api_key_rate_limits", "ip_rate_limits",
  "api_response_cache", "api_metrics_hourly", "provider_usage",
  "provider_usage_media", "provider_request_budget", "provider_token_buckets",
  "provider_rate_limits", "provider_key_state", "enrichment_cache",
  "scheduled_job_runs", "catalog_sync_outbox", "catalog_sync_applied",
  "catalog_sync_state", "database_sync_changes", "recommendation_cache",
  "recommendation_person_cache", "recommendation_features", "catalog_stats",
  "api_migrations", "external_dump_state", "imdb_dataset_state",
  "skipdb_segments", "skipdb_sync_state", "stg_imdb_akas",
  "stg_imdb_covered_seasons", "stg_imdb_episodes", "stg_imdb_ratings",
]);

export function parseConfiguredSyncTables(raw: string | undefined): Set<string> {
  const tables = (raw ?? "")
    .split(",")
    .map((value) => value.trim().toLowerCase())
    .filter(Boolean);
  if (tables.length === 0) {
    throw new Error("SYNC_TABLES must contain an explicit non-empty allowlist of tables");
  }
  const invalid = tables.filter((table) => !/^[a-z_][a-z0-9_]*$/.test(table));
  if (invalid.length) {
    throw new Error(`SYNC_TABLES contains invalid table names: ${invalid.join(", ")}`);
  }
  const forbidden = tables.filter((table) => TECHNICAL_SYNC_TABLES.has(table));
  if (forbidden.length) {
    throw new Error(`SYNC_TABLES contains technical tables that are not allowed: ${forbidden.join(", ")}`);
  }
  return new Set(tables);
}

function configuredTables() {
  return parseConfiguredSyncTables(process.env.SYNC_TABLES);
}

async function loadSchema(client: PoolClient): Promise<SyncSchema> {
  const allowed = configuredTables();
  const tableRows = await client.query<{ table_name: string }>(`
    SELECT c.relname AS table_name
    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='public' AND c.relkind IN ('r','p')
      AND EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid=c.oid AND i.indisprimary)
    ORDER BY c.relname`);
  const names = tableRows.rows.map((row) => row.table_name.toLowerCase()).filter((name) => allowed.has(name));
  const tables: Record<string, TableMeta> = {};
  for (const table of names) {
    const columns = await client.query<Column>(`
      SELECT column_name AS name,data_type,is_identity,is_generated
      FROM information_schema.columns
      WHERE table_schema='public' AND table_name=$1 ORDER BY ordinal_position`, [table]);
    const keys = await client.query<{ name: string }>(`
      SELECT a.attname AS name
      FROM pg_index i
      JOIN unnest(i.indkey) WITH ORDINALITY AS k(attnum,ord) ON TRUE
      JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=k.attnum
      WHERE i.indrelid=$1::regclass AND i.indisprimary ORDER BY k.ord`, [`public.${table}`]);
    tables[table] = { columns: columns.rows, primaryKey: keys.rows.map((row) => row.name), dependencies: [] };
  }
  const foreignKeys = await client.query<{ table_name: string; referenced_table: string }>(`
    SELECT DISTINCT tc.table_name,ccu.table_name AS referenced_table
    FROM information_schema.table_constraints tc
    JOIN information_schema.constraint_column_usage ccu
      ON ccu.constraint_schema=tc.constraint_schema AND ccu.constraint_name=tc.constraint_name
    WHERE tc.constraint_type='FOREIGN KEY' AND tc.table_schema='public' AND ccu.table_schema='public'`);
  for (const row of foreignKeys.rows) {
    if (tables[row.table_name] && tables[row.referenced_table]) tables[row.table_name].dependencies.push(row.referenced_table);
  }
  const order: string[] = [];
  const visited = new Set<string>();
  const visiting = new Set<string>();
  const visit = (table: string) => {
    if (visited.has(table)) return;
    if (visiting.has(table)) throw new Error(`Cyclic foreign keys are not supported by sync: ${table}`);
    visiting.add(table);
    for (const dependency of tables[table].dependencies) visit(dependency);
    visiting.delete(table);
    visited.add(table);
    order.push(table);
  };
  for (const table of names) visit(table);
  return { tables, order };
}

export async function syncSchema() {
  return withClient((client) => loadSchema(client));
}

export async function syncManifest(table: string) {
  return withClient(async (client) => {
    const schema = await loadSchema(client);
    const meta = schema.tables[table];
    if (!meta) throw new Error(`Unsupported sync table: ${table}`);
    const rows = await client.query<{ row_json: string }>(`SELECT row_to_json(t)::text AS row_json FROM (SELECT * FROM ${quote(table)}) t`);
    return { primaryKey: meta.primaryKey, rows: rows.rows.map((row) => row.row_json) };
  });
}

export async function applySync(payload: { tables?: Record<string, { upserts?: Record<string, unknown>[]; deletes?: Record<string, unknown>[] }> }) {
  const names = Object.keys(payload.tables ?? {});
  if (!names.length) throw new Error("tables is required");
  return withClient(async (client) => {
    const schema = await loadSchema(client);
    if (names.some((table) => !schema.tables[table])) throw new Error("Payload contains an unsupported table");
    const operationCount = names.reduce((count, table) => count + (payload.tables![table].upserts?.length ?? 0) + (payload.tables![table].deletes?.length ?? 0), 0);
    if (operationCount > 2_000) throw new Error("A sync batch cannot contain more than 2000 operations");
    await client.query("BEGIN");
    try {
      await client.query("SELECT pg_advisory_xact_lock(hashtext('kino-api:database-sync'))");
      await client.query(
        "SELECT set_config('kino.sync_applying','true',true), set_config('kino.catalog_sync_applying','true',true)",
      );
      const selected = new Set(names);
      for (const table of [...schema.order].reverse().filter((name) => selected.has(name))) {
        const meta = schema.tables[table];
        for (const key of payload.tables![table].deletes ?? []) {
          const unknown = Object.keys(key).filter((name) => !meta.primaryKey.includes(name));
          const values = meta.primaryKey.map((name) => key[name]);
          if (unknown.length || values.some((value) => value === undefined)) throw new Error(`Invalid primary key for ${table}`);
          await client.query(`DELETE FROM ${quote(table)} WHERE ${meta.primaryKey.map((name, i) => `${quote(name)}=$${i + 1}`).join(" AND ")}`, values);
        }
      }
      for (const table of schema.order.filter((name) => selected.has(name))) {
        const meta = schema.tables[table];
        const knownColumns = new Set(meta.columns.map((column) => column.name));
        for (const row of payload.tables![table].upserts ?? []) {
          if (Object.keys(row).some((name) => !knownColumns.has(name))) throw new Error(`Unknown column in ${table}`);
          const columns = meta.columns.filter((column) => column.is_generated === "NEVER" && row[column.name] !== undefined);
          if (meta.primaryKey.some((name) => row[name] === undefined)) throw new Error(`Missing primary key for ${table}`);
          const values = columns.map((column) => column.data_type === "jsonb" || column.data_type === "json" ? row[column.name] === null ? null : JSON.stringify(row[column.name]) : row[column.name]);
          const placeholders = columns.map((column, i) => column.data_type === "jsonb" ? `$${i + 1}::jsonb` : column.data_type === "json" ? `$${i + 1}::json` : `$${i + 1}`);
          const updates = columns.filter((column) => !meta.primaryKey.includes(column.name)).map((column) => `${quote(column.name)}=EXCLUDED.${quote(column.name)}`);
          const overrideIdentity = columns.some((column) => column.is_identity === "YES") ? " OVERRIDING SYSTEM VALUE" : "";
          await client.query(`INSERT INTO ${quote(table)} (${columns.map((column) => quote(column.name)).join(",")})${overrideIdentity} VALUES (${placeholders.join(",")}) ON CONFLICT (${meta.primaryKey.map(quote).join(",")}) DO ${updates.length ? `UPDATE SET ${updates.join(",")}` : "NOTHING"}`, values);
        }
      }
      await client.query("COMMIT");
      return { tables: names, operations: operationCount };
    } catch (cause) {
      await client.query("ROLLBACK");
      throw cause;
    }
  });
}
