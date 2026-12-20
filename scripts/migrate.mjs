import "./kino-config.mjs";
import { readFile, readdir } from "node:fs/promises";
import { resolve } from "node:path";
import pg from "pg";

const connectionString = process.env.DATABASE_URL;
if (!connectionString) throw new Error("DATABASE_URL is required");

const client = new pg.Client({ connectionString });
await client.connect();
try {
  await client.query("SELECT pg_advisory_lock(hashtext('kino-api:migrations'))");

  const baseline = await client.query(`
    SELECT to_regclass('public.titles') AS titles,
           to_regclass('public.items_minimal') AS items_minimal
  `);
  const hasBaseline = Boolean(baseline.rows[0].titles || baseline.rows[0].items_minimal);

  if (!hasBaseline) {
    console.error(
      "[migrate] database schema baseline not found: neither public.titles nor public.items_minimal exists.",
    );
    console.error(
      "[migrate] Restore the public catalog dump before starting the app. Bundled migrations only update an existing installation and do not create the base schema.",
    );
    process.exitCode = 1;
  } else {
    await client.query(`CREATE TABLE IF NOT EXISTS api_migrations (
      name TEXT PRIMARY KEY,
      applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )`);
    const directory = resolve(process.cwd(), "migrations");
    const files = (await readdir(directory)).filter((file) => file.endsWith(".sql")).sort();
    for (const file of files) {
      const applied = await client.query("SELECT 1 FROM api_migrations WHERE name = $1", [file]);
      if (applied.rowCount) continue;
      const sql = await readFile(resolve(directory, file), "utf8");
      const noTransaction = sql.includes("-- no-transaction");
      if (!noTransaction) await client.query("BEGIN");
      try {
        if (noTransaction) {
          // The marker is metadata, not SQL.  Strip it before splitting so the
          // first statement (often ALTER TABLE before CREATE INDEX CONCURRENTLY)
          // is not silently dropped.
          const body = sql.replace(/^\s*--\s*no-transaction\s*/i, "");
          // Split only real statements: full-line SQL comments may contain
          // semicolons and must not create truncated fragments.
          const statements = body
            .split(/\r?\n/)
            .filter((line) => !line.trimStart().startsWith("--"))
            .join("\n")
            .split(";")
            .map((value) => value.trim())
            .filter(Boolean);
          for (const statement of statements) {
            if (statement) await client.query(statement);
          }
        } else {
          await client.query(sql);
        }
        await client.query("INSERT INTO api_migrations (name) VALUES ($1)", [file]);
        if (!noTransaction) await client.query("COMMIT");
        console.log(`Applied ${file}`);
      } catch (error) {
        if (!noTransaction) await client.query("ROLLBACK");
        throw error;
      }
    }
  }
} finally {
  await client.query("SELECT pg_advisory_unlock(hashtext('kino-api:migrations'))").catch(() => undefined);
  await client.end();
}
