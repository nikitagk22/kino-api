import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

type QueryResult = { rows: Record<string, unknown>[]; rowCount: number };

const dbMock = vi.hoisted(() => {
  const queries: { sql: string; values: unknown[] }[] = [];
  let tables = ["titles"];

  function respond(sql: string): QueryResult {
    const text = sql.replace(/\s+/g, " ").trim().toLowerCase();
    if (text.includes("select c.relname as table_name")) {
      return { rows: tables.map((table_name) => ({ table_name })), rowCount: tables.length };
    }
    if (text.includes("from information_schema.columns")) {
      return {
        rows: [{ name: "id", data_type: "integer", is_identity: "NO", is_generated: "NEVER" }],
        rowCount: 1,
      };
    }
    if (text.includes("from pg_index i join unnest")) {
      return { rows: [{ name: "id" }], rowCount: 1 };
    }
    if (text.includes("foreign key")) {
      return { rows: [], rowCount: 0 };
    }
    return { rows: [], rowCount: 0 };
  }

  const query = vi.fn(async (sql: string, values: unknown[] = []) => {
    queries.push({ sql, values });
    return respond(sql);
  });
  const withClient = vi.fn(async (
    handler: (client: { query: (sql: string, values?: unknown[]) => Promise<QueryResult> }) => Promise<unknown>,
  ) => handler({
    query: async (sql: string, values: unknown[] = []) => {
      queries.push({ sql, values });
      return respond(sql);
    },
  }));

  return {
    queries,
    query,
    withClient,
    setTables(next: string[]) {
      tables = next;
    },
  };
});

vi.mock("../lib/db", () => ({
  query: dbMock.query,
  withClient: dbMock.withClient,
  queryPrepared: vi.fn(),
  poolStats: vi.fn(),
  closePool: vi.fn(),
}));

import {
  applySync,
  parseConfiguredSyncTables,
  syncSchema,
  TECHNICAL_SYNC_TABLES,
} from "../lib/database-sync";

const originalSyncTables = process.env.SYNC_TABLES;

beforeEach(() => {
  dbMock.queries.length = 0;
  dbMock.setTables(["titles", "users"]);
});

afterEach(() => {
  if (originalSyncTables === undefined) delete process.env.SYNC_TABLES;
  else process.env.SYNC_TABLES = originalSyncTables;
});

describe("legacy database sync allowlist", () => {
  it("requires an explicit non-empty table allowlist", () => {
    expect(() => parseConfiguredSyncTables(undefined)).toThrow(/explicit non-empty allowlist/);
    expect(() => parseConfiguredSyncTables(" , ")).toThrow(/explicit non-empty allowlist/);
  });

  it("rejects technical and sensitive tables", () => {
    for (const table of ["users", "user_api_keys", "user_sessions", "telegram_login_challenges", "api_response_cache"]) {
      expect(TECHNICAL_SYNC_TABLES.has(table)).toBe(true);
      expect(() => parseConfiguredSyncTables(`titles,${table}`)).toThrow(/technical tables/);
    }
  });

  it("fails closed before querying the database when sync tables are not configured", async () => {
    delete process.env.SYNC_TABLES;
    await expect(syncSchema()).rejects.toThrow(/SYNC_TABLES/);
    expect(dbMock.queries).toEqual([]);
  });

  it("only exposes explicitly allowlisted tables", async () => {
    process.env.SYNC_TABLES = "titles,seasons";
    const schema = await syncSchema();
    expect(Object.keys(schema.tables)).toEqual(["titles"]);
    expect(schema.order).toEqual(["titles"]);
  });
});

describe("legacy import transaction flags", () => {
  it("suppresses both legacy and catalog sync triggers during apply", async () => {
    process.env.SYNC_TABLES = "titles";
    await applySync({ tables: { titles: { upserts: [{ id: 1 }] } } });
    const sql = dbMock.queries.map((entry) => entry.sql).join("\n");
    expect(sql).toContain("set_config('kino.sync_applying','true',true)");
    expect(sql).toContain("set_config('kino.catalog_sync_applying','true',true)");
    expect(sql.indexOf("kino.catalog_sync_applying")).toBeLessThan(sql.indexOf("INSERT INTO"));
    expect(sql).toContain("COMMIT");
  });
});
