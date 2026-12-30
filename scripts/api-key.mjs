#!/usr/bin/env node
/**
 * API key helper for Kino API.
 *
 *   node scripts/api-key.mjs generate
 *     Generate a static key for app.api.keys / API_KEYS.
 *
 *   node scripts/api-key.mjs create [--name "CLI key"] [--limit 8] [--user @name]
 *     Generate a KinoAPI... key, store only its hash in user_api_keys and print
 *     the key once. Without --user the key belongs to a local service account
 *     (users.is_service = true), so no Telegram login is required.
 */
import { createHash, randomBytes } from "node:crypto";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

export const DEFAULT_API_KEY_PREFIX = "KinoAPI";

export function hashApiKey(key) {
  return createHash("sha256").update(key).digest("hex");
}

export function generateApiKey({ prefix = DEFAULT_API_KEY_PREFIX } = {}) {
  const normalized = String(prefix ?? "").trim() || DEFAULT_API_KEY_PREFIX;
  if (!/^[A-Za-z0-9_-]{1,32}$/.test(normalized)) {
    throw new Error("API key prefix must contain 1-32 letters, digits, '_' or '-'");
  }
  return `${normalized}${randomBytes(32).toString("base64url")}`;
}

export function parseCliArgs(argv) {
  const args = [...argv];
  const command = args.shift() ?? "help";
  const options = {};
  while (args.length > 0) {
    const raw = args.shift();
    if (!raw.startsWith("--")) throw new Error(`Unexpected argument: ${raw}`);
    const equalIndex = raw.indexOf("=");
    const key = (equalIndex >= 0 ? raw.slice(0, equalIndex) : raw).slice(2);
    if (key === "help" || key === "json") {
      options[key] = true;
      continue;
    }
    if (!["prefix", "name", "limit", "user", "database-url"].includes(key)) {
      throw new Error(`Unknown option: --${key}`);
    }
    const value = equalIndex >= 0 ? raw.slice(equalIndex + 1) : args.shift();
    if (value === undefined || value === "") throw new Error(`Option --${key} requires a value`);
    options[key] = value;
  }
  return { command, options };
}

function parseRateLimit(value) {
  if (value === undefined) return null;
  const parsed = Number(value);
  if (!Number.isInteger(parsed) || parsed < 1 || parsed > 30) {
    throw new Error("--limit must be an integer from 1 to 30 requests per second");
  }
  return parsed;
}

function printHelp() {
  console.log(`Usage:
  node scripts/api-key.mjs generate [--prefix KinoAPI] [--json]
  node scripts/api-key.mjs create [--name "CLI key"] [--limit 1..30] [--prefix KinoAPI] [--user <id|@username>] [--database-url <url>] [--json]

Commands:
  generate   Print a new static key for config/kino.yml (app.api.keys) or .env (API_KEYS).
  create     Insert a new key into PostgreSQL (user_api_keys) and print it once.
             Without --user the key is attached to a local service account (migration 133).
`);
}

function generateCommand(options) {
  const key = generateApiKey({ prefix: options.prefix });
  if (options.json) {
    console.log(JSON.stringify({ key, prefix: options.prefix ?? DEFAULT_API_KEY_PREFIX }, null, 2));
    return;
  }
  console.log(key);
  console.log("");
  console.log("config/kino.yml:");
  console.log("app:");
  console.log("  api:");
  console.log("    keys:");
  console.log(`      - "${key}"`);
  console.log("");
  console.log(".env:");
  console.log(`API_KEYS=${key}`);
  if (options.prefix) console.log(`# prefix: ${options.prefix}`);
}

async function loadDatabaseConfig() {
  // kino-config.mjs logs the loaded path; keep CLI output machine-readable.
  const logInfo = console.info;
  console.info = () => {};
  try {
    await import("./kino-config.mjs");
  } finally {
    console.info = logInfo;
  }
}

async function resolveOwner(client, selector) {
  if (selector) {
    if (/^\d+$/.test(selector)) {
      const found = await client.query(
        `SELECT id, username, telegram_id::text AS telegram_id, is_service
           FROM users WHERE id = $1`,
        [Number(selector)],
      );
      if (found.rows[0]) return found.rows[0];
      throw new Error(`User with id=${selector} not found`);
    }
    const username = selector.replace(/^@/, "");
    const found = await client.query(
      `SELECT id, username, telegram_id::text AS telegram_id, is_service
         FROM users
        WHERE lower(username) = lower($1)
           OR lower(username) = lower($2)
           OR lower(telegram_username) = lower($1)
        ORDER BY id
        LIMIT 1`,
      [username, `@${username}`],
    );
    if (found.rows[0]) return found.rows[0];
    throw new Error(`User ${selector} not found`);
  }

  for (let attempt = 0; attempt < 5; attempt += 1) {
    const existing = await client.query(
      `SELECT id, username, telegram_id::text AS telegram_id, is_service
         FROM users
        WHERE is_service = TRUE
        ORDER BY id
        LIMIT 1`,
    );
    if (existing.rows[0]) return existing.rows[0];

    const username = attempt === 0 ? "local-api" : `local-api-${randomBytes(4).toString("hex")}`;
    try {
      const inserted = await client.query(
        `INSERT INTO users (username, is_service)
         VALUES ($1, TRUE)
         RETURNING id, username, telegram_id::text AS telegram_id, is_service`,
        [username],
      );
      return inserted.rows[0];
    } catch (cause) {
      if (cause?.code === "23505") continue;
      if (cause?.code === "42703") {
        throw new Error("Database schema is missing migration 133_service_api_keys.sql; run migrations first");
      }
      throw cause;
    }
  }
  throw new Error("Could not create or find the local service user");
}

async function createCommand(options) {
  if (options["database-url"]) process.env.DATABASE_URL = options["database-url"];
  await loadDatabaseConfig();
  const connectionString = process.env.DATABASE_URL;
  if (!connectionString) {
    throw new Error("DATABASE_URL is required (or DB_HOST/DB_PORT/DB_USER/DB_PASSWORD/DB_NAME)");
  }
  const rateLimit = parseRateLimit(options.limit);
  const name = String(options.name ?? "CLI key").trim().slice(0, 60) || "CLI key";
  const key = generateApiKey({ prefix: options.prefix });

  const { default: pg } = await import("pg");
  const client = new pg.Client({ connectionString, application_name: "kino-api-key-cli" });
  await client.connect();
  try {
    await client.query("BEGIN");
    const owner = await resolveOwner(client, options.user);
    const inserted = await client.query(
      `INSERT INTO user_api_keys (user_id, name, key_prefix, key_hash, rate_limit)
       VALUES ($1, $2, $3, $4, $5)
       RETURNING id, name, key_prefix, rate_limit, created_at`,
      [owner.id, name, key.slice(0, 18), hashApiKey(key), rateLimit],
    );
    await client.query("COMMIT");
    const record = inserted.rows[0];
    if (options.json) {
      console.log(JSON.stringify({
        key,
        record: {
          id: record.id,
          name: record.name,
          keyPrefix: record.key_prefix,
          rateLimit: record.rate_limit,
          createdAt: record.created_at,
        },
        owner: {
          id: owner.id,
          username: owner.username,
          isService: owner.is_service,
        },
      }, null, 2));
      return;
    }
    console.log("API key created (shown only once):");
    console.log(key);
    console.log("");
    console.log(`id: ${record.id}`);
    console.log(`name: ${record.name}`);
    console.log(`owner: ${owner.username} (user id ${owner.id}${owner.is_service ? ", local service" : ""})`);
    console.log(`rate limit: ${record.rate_limit ?? "default from API_RATE_LIMIT_PER_SECOND"}`);
  } catch (cause) {
    await client.query("ROLLBACK").catch(() => undefined);
    if (cause?.code === "42703") {
      throw new Error("Database schema is missing migration 133_service_api_keys.sql; run migrations first");
    }
    throw cause;
  } finally {
    await client.end();
  }
}

async function main() {
  const { command, options } = parseCliArgs(process.argv.slice(2));
  if (options.help || command === "help" || command === "--help") {
    printHelp();
    return;
  }
  if (command === "generate") {
    generateCommand(options);
    return;
  }
  if (command === "create") {
    await createCommand(options);
    return;
  }
  throw new Error(`Unknown command: ${command}`);
}

const entryPoint = process.argv[1] ? pathToFileURL(resolve(process.argv[1])).href : "";
if (entryPoint && import.meta.url === entryPoint) {
  main().catch((cause) => {
    console.error(`[api-key] ${cause instanceof Error ? cause.message : String(cause)}`);
    process.exitCode = 1;
  });
}
