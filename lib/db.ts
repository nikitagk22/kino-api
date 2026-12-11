import { Pool, type PoolClient, type QueryResultRow } from "pg";

declare global {
  var kinoPool: Pool | undefined;
}

function createPool() {
  const connectionString = process.env.DATABASE_URL;
  if (!connectionString) throw new Error("DATABASE_URL is not configured");
  const pool = new Pool({
    connectionString,
    max: positiveInteger(process.env.DB_POOL_MAX, 1, 100),
    idleTimeoutMillis: 30_000,
    connectionTimeoutMillis: 3_000,
    statement_timeout: 12_000,
    query_timeout: 15_000,
    application_name: "kino-api",
    keepAlive: true,
  });
  pool.on("error", (cause) => console.error("[database] idle client error", cause));
  return pool;
}

function getPool() {
  global.kinoPool ??= createPool();
  return global.kinoPool;
}

function positiveInteger(value: string | undefined, min: number, max: number) {
  const parsed = Number(value);
  if (!Number.isInteger(parsed)) throw new Error(`Expected an integer environment value, got ${value ?? "undefined"}`);
  return Math.min(max, Math.max(min, parsed));
}

export async function query<T extends QueryResultRow>(text: string, values: unknown[] = []) {
  return getPool().query<T>(text, values);
}

/**
 * Named prepared statement for a static hot query. PostgreSQL caches the plan
 * after the first execution, removing the 5-10 ms planning cost of the wide
 * title card and filmography selects.
 */
export async function queryPrepared<T extends QueryResultRow>(name: string, text: string, values: unknown[] = []) {
  return getPool().query<T>({ name, text, values });
}

export async function withClient<T>(handler: (client: PoolClient) => Promise<T>) {
  const client = await getPool().connect();
  try {
    return await handler(client);
  } finally {
    client.release();
  }
}

export function poolStats() {
  const pool = getPool();
  return { total: pool.totalCount, idle: pool.idleCount, waiting: pool.waitingCount };
}

export async function closePool() {
  const pool = global.kinoPool;
  if (!pool) return;
  global.kinoPool = undefined;
  await pool.end();
}
