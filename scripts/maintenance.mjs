import "./kino-config.mjs";
import { spawn } from "node:child_process";
import { mkdir, readdir, rename, stat, unlink } from "node:fs/promises";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import pg from "pg";
import { exportMetrics } from "./export-metrics.mjs";

export const JOB_NAME = "database-maintenance";
const BACKUP_FILE_PATTERN = /^kino-api-\d{8}T\d{6}Z\.dump$/;
const BACKUP_PARTIAL_PATTERN = /^kino-api-\d{8}T\d{6}Z\.dump\.partial$/;
const DEFAULT_CACHE_BATCH_SIZE = 5000;
const DEFAULT_CACHE_MAX_BATCHES = 100;

// Derived caches are rebuilt on demand after a restore and dominate the dump size.
export const BACKUP_EXCLUDED_TABLE_DATA = Object.freeze([
  "recommendation_cache",
  "recommendation_person_cache",
  "api_response_cache",
  "enrichment_cache",
]);

export function boundedInteger(value, min, max) {
  const parsed = Number(value);
  if (!Number.isInteger(parsed)) throw new Error(`Expected an integer environment value, got ${value ?? "undefined"}`);
  return Math.min(max, Math.max(min, parsed));
}

export function parseTime(value) {
  const match = /^(\d{2}):(\d{2})$/.exec(value);
  const hour = Number(match?.[1]);
  const minute = Number(match?.[2]);
  if (!match || hour > 23 || minute > 59) throw new Error("MAINTENANCE_RUN_AT must use 24-hour HH:MM format");
  return [hour, minute];
}

export function getMaintenanceSettings(env = process.env) {
  const connectionString = env.DATABASE_URL;
  if (!connectionString) throw new Error("DATABASE_URL is required");
  const [runHour, runMinute] = parseTime(env.MAINTENANCE_RUN_AT);
  return {
    connectionString,
    metricsPath: env.METRICS_PATH,
    enabled: env.MAINTENANCE_ENABLED !== "false",
    timeZone: env.MAINTENANCE_TIMEZONE,
    runAt: env.MAINTENANCE_RUN_AT,
    runHour,
    runMinute,
    backupDir: env.BACKUP_DIR,
    retentionDays: boundedInteger(env.BACKUP_RETENTION_DAYS, 1, 3650),
    retentionCount: boundedInteger(env.BACKUP_RETENTION_COUNT, 1, 30),
    backupIntervalDays: boundedInteger(env.BACKUP_INTERVAL_DAYS, 1, 30),
  };
}

export function localClock(timeZone = process.env.MAINTENANCE_TIMEZONE, now = new Date()) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(now);
  const value = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  return {
    date: `${value.year}-${value.month}-${value.day}`,
    hour: Number(value.hour),
    minute: Number(value.minute),
  };
}

export async function pgDump(target, connectionString) {
  const database = new URL(connectionString);
  const environment = {
    ...process.env,
    PGHOST: database.hostname,
    PGPORT: database.port || "5432",
    PGUSER: decodeURIComponent(database.username),
    PGPASSWORD: decodeURIComponent(database.password),
    PGDATABASE: decodeURIComponent(database.pathname.replace(/^\//, "")),
  };
  await new Promise((resolvePromise, reject) => {
    const child = spawn("pg_dump", [
      "--format=custom",
      "--compress=9",
      "--no-owner",
      ...BACKUP_EXCLUDED_TABLE_DATA.map((table) => `--exclude-table-data=public.${table}`),
      `--file=${target}`,
    ], { env: environment, stdio: "inherit" });
    child.once("error", reject);
    child.once("exit", (code) => code === 0 ? resolvePromise() : reject(new Error(`pg_dump exited with code ${code}`)));
  });
}

async function removeIfExists(path) {
  try {
    await unlink(path);
  } catch (cause) {
    if (cause?.code !== "ENOENT") throw cause;
  }
}

async function cleanupPartialBackups(backupDir) {
  let names;
  try {
    names = await readdir(backupDir);
  } catch (cause) {
    if (cause?.code === "ENOENT") return;
    throw cause;
  }
  for (const name of names) {
    if (BACKUP_PARTIAL_PATTERN.test(name)) await removeIfExists(join(backupDir, name));
  }
}

/**
 * Run pg_dump into a temporary file and only publish the final `.dump` name
 * after a non-empty dump completes.  A failed or partial dump therefore never
 * becomes the latest backup and cannot suppress the next scheduled attempt.
 */
export async function createBackupAtomically({
  backupDir,
  connectionString,
  dump = pgDump,
  now = new Date(),
  log = console.log,
} = {}) {
  await mkdir(backupDir, { recursive: true });
  await cleanupPartialBackups(backupDir);
  const timestamp = now.toISOString().replace(/[-:]/g, "").replace(/\.\d{3}Z$/, "Z");
  const target = join(backupDir, `kino-api-${timestamp}.dump`);
  const partial = `${target}.partial`;
  await removeIfExists(partial);
  try {
    await dump(partial, connectionString);
    const details = await stat(partial).catch(() => null);
    if (!details || !details.isFile() || details.size <= 0) {
      throw new Error("pg_dump did not produce a non-empty backup file");
    }
    await rename(partial, target);
    log(JSON.stringify({ event: "backup_created", target, sizeBytes: details.size, excludedTableData: BACKUP_EXCLUDED_TABLE_DATA }));
    return { target, sizeBytes: details.size };
  } catch (cause) {
    await removeIfExists(partial).catch(() => undefined);
    throw cause;
  }
}

export async function pruneBackups(
  backupDir,
  { retentionDays, retentionCount },
  now = Date.now(),
) {
  await cleanupPartialBackups(backupDir);
  const cutoff = now - retentionDays * 86_400_000;
  const backups = [];
  for (const name of await readdir(backupDir)) {
    if (!BACKUP_FILE_PATTERN.test(name)) continue;
    const path = join(backupDir, name);
    const details = await stat(path).catch(() => null);
    if (!details) continue;
    backups.push({ name, path, mtimeMs: details.mtimeMs });
  }
  backups.sort((a, b) => b.mtimeMs - a.mtimeMs);
  for (const [index, backup] of backups.entries()) {
    if (index >= retentionCount || backup.mtimeMs < cutoff) await removeIfExists(backup.path);
  }
}

export async function latestBackupMtime(backupDir) {
  try {
    let latest = 0;
    for (const name of await readdir(backupDir)) {
      if (!BACKUP_FILE_PATTERN.test(name)) continue;
      const details = await stat(join(backupDir, name)).catch(() => null);
      if (!details) continue;
      latest = Math.max(latest, details.mtimeMs);
    }
    return latest || null;
  } catch (cause) {
    if (cause?.code === "ENOENT") return null;
    throw cause;
  }
}

export function backupIsDue(lastMtimeMs, now = Date.now(), intervalDays = 2) {
  return !lastMtimeMs || now - lastMtimeMs >= intervalDays * 86_400_000;
}

export async function resetExpiredIntroDb(client) {
  // 1. Reset recent titles checked > 3 days ago (both movies and series)
  const recentMovies = await client.query(`
    UPDATE titles
    SET introdb_status = 'pending', introdb_updated_at = NOW()
    WHERE introdb_status = 'not_found'
      AND introdb_updated_at < NOW() - INTERVAL '3 days'
      AND (
        (release_date IS NOT NULL AND release_date >= (CURRENT_DATE - INTERVAL '60 days')::text)
        OR (year >= EXTRACT(YEAR FROM CURRENT_DATE)::int)
      );
  `);

  const recentEpisodes = await client.query(`
    UPDATE episodes
    SET introdb_status = 'pending', introdb_updated_at = NOW()
    WHERE introdb_status = 'not_found'
      AND introdb_updated_at < NOW() - INTERVAL '3 days'
      AND (air_date IS NOT NULL AND air_date >= (CURRENT_DATE - INTERVAL '60 days')::text);
  `);

  // 2. Rolling monthly reset: older titles checked > 30 days ago
  // Reset in batches ordered by rating/popularity so that the worker gets fresh high-value items
  const oldMovies = await client.query(`
    WITH targets AS (
      SELECT id FROM titles
      WHERE introdb_status = 'not_found'
        AND media_type = 'movie'
        AND introdb_updated_at < NOW() - INTERVAL '30 days'
      ORDER BY GREATEST(COALESCE(rating_kp, 0), COALESCE(rating_imdb, 0), COALESCE(rating_tmdb, 0)) DESC,
               popularity DESC NULLS LAST
      LIMIT 25000
    )
    UPDATE titles m
    SET introdb_status = 'pending', introdb_updated_at = NOW()
    FROM targets t
    WHERE m.id = t.id AND m.media_type = 'movie';
  `);

  const oldTvShows = await client.query(`
    WITH targets AS (
      SELECT id FROM titles
      WHERE introdb_status = 'not_found'
        AND media_type = 'tv'
        AND introdb_updated_at < NOW() - INTERVAL '30 days'
      ORDER BY GREATEST(COALESCE(rating_kp, 0), COALESCE(rating_imdb, 0), COALESCE(rating_tmdb, 0)) DESC,
               popularity DESC NULLS LAST
      LIMIT 10000
    )
    UPDATE titles m
    SET introdb_status = 'pending', introdb_updated_at = NOW()
    FROM targets t
    WHERE m.id = t.id AND m.media_type = 'tv';
  `);

  const oldEpisodes = await client.query(`
    WITH targets AS (
      SELECT id FROM episodes
      WHERE introdb_status = 'not_found'
        AND introdb_updated_at < NOW() - INTERVAL '30 days'
      LIMIT 50000
    )
    UPDATE episodes e
    SET introdb_status = 'pending', introdb_updated_at = NOW()
    FROM targets t
    WHERE e.id = t.id;
  `);

  // 3. Mark TV shows back to 'pending' if any of their episodes were reset to pending
  const resetTvShows = await client.query(`
    UPDATE titles im
    SET introdb_status = 'pending', introdb_updated_at = NOW()
    WHERE im.media_type = 'tv'
      AND im.introdb_status != 'pending'
      AND EXISTS (
        SELECT 1 FROM seasons s
        JOIN episodes e ON e.season_id = s.id
        WHERE s.tmdb_id = im.id AND s.media_type = 'tv' AND e.introdb_status = 'pending'
      );
  `);

  console.log(JSON.stringify({
    event: "introdb_expired_reset",
    recentMovies: recentMovies.rowCount,
    recentEpisodes: recentEpisodes.rowCount,
    oldMovies: oldMovies.rowCount,
    oldTvShows: oldTvShows.rowCount,
    oldEpisodes: oldEpisodes.rowCount,
    resetTvShows: resetTvShows.rowCount,
  }));
}

export async function resetOmdbRateLimited(client) {
  // OMDb's lazy cache marks a title terminal after the provider quota is hit.
  // Retry it after a full day so a temporary quota exhaustion does not hide
  // ratings forever.  The API also has a per-request cooldown; this cleanup
  // covers rows that are never requested again.
  const result = await client.query(`
    UPDATE titles
    SET omdb_status = NULL, updated_at = NOW()
    WHERE omdb_status = 'rate_limited'
      AND updated_at < NOW() - INTERVAL '24 hours';
  `);
  console.log(JSON.stringify({ event: "omdb_rate_limited_reset", rows: result.rowCount }));
  return result.rowCount ?? 0;
}

export const CLEANUP_STATEMENTS = Object.freeze([
  "DELETE FROM user_sessions WHERE expires_at < NOW()",
  "DELETE FROM telegram_login_challenges WHERE expires_at < NOW() - INTERVAL '1 day' OR used_at < NOW() - INTERVAL '1 day'",
  "DELETE FROM telegram_oidc_states WHERE expires_at < NOW() - INTERVAL '1 day' OR used_at < NOW() - INTERVAL '1 day'",
  "DELETE FROM auth_rate_limits WHERE window_started_at < NOW() - INTERVAL '1 day'",
  "DELETE FROM api_key_rate_limits WHERE updated_at < NOW() - INTERVAL '1 day'",
  "DELETE FROM ip_rate_limits WHERE last_seen_at < NOW() - INTERVAL '30 days' AND (banned_until IS NULL OR banned_until < NOW())",
  "DELETE FROM enrichment_cache WHERE expires_at < NOW() - INTERVAL '7 days'",
  "DELETE FROM recommendation_cache WHERE expires_at < NOW() - INTERVAL '7 days'",
  "DELETE FROM provider_rate_limits WHERE updated_at < NOW() - INTERVAL '1 day'",
  "DELETE FROM provider_usage_media WHERE day < CURRENT_DATE - INTERVAL '2 days'",
  "DELETE FROM provider_usage WHERE day < CURRENT_DATE - INTERVAL '30 days'",
  "DELETE FROM api_metrics_hourly WHERE bucket_hour < NOW() - INTERVAL '30 days'",
]);

// Migration 131 adds an index on api_response_cache(expires_at), so batch
// selection can use it without a leading namespace predicate.
export const API_RESPONSE_CACHE_CLEANUP_SQL = `
  WITH expired AS (
    SELECT namespace, cache_key
    FROM api_response_cache
    WHERE expires_at <= NOW()
    ORDER BY expires_at
    LIMIT $1
  )
  DELETE FROM api_response_cache c
  USING expired e
  WHERE c.namespace = e.namespace AND c.cache_key = e.cache_key
`;

// recommendation_person_cache has no expires_at index; delete in bounded PK
// batches to keep row locks short on large installs.
export const PERSON_CACHE_CLEANUP_SQL = `
  WITH expired AS (
    SELECT person_id, profession
    FROM recommendation_person_cache
    WHERE expires_at <= NOW()
    ORDER BY person_id, profession
    LIMIT $1
  )
  DELETE FROM recommendation_person_cache c
  USING expired e
  WHERE c.person_id = e.person_id AND c.profession = e.profession
`;

async function deleteExpiredCacheBatched(client, table, sql, { batchSize, maxBatches }) {
  let total = 0;
  let batches = 0;
  let more = true;
  while (more && batches < maxBatches) {
    const result = await client.query(sql, [batchSize]);
    batches += 1;
    const rows = result.rowCount ?? 0;
    total += rows;
    more = rows >= batchSize;
  }
  console.log(JSON.stringify({ event: "cleanup", table, rows: total, batches }));
  return { rows: total, batches, truncated: more };
}

export async function cleanupExpiredCaches(
  client,
  { batchSize = DEFAULT_CACHE_BATCH_SIZE, maxBatches = DEFAULT_CACHE_MAX_BATCHES } = {},
) {
  const results = {};
  results.api_response_cache = await deleteExpiredCacheBatched(
    client,
    "api_response_cache",
    API_RESPONSE_CACHE_CLEANUP_SQL,
    { batchSize, maxBatches },
  );
  results.recommendation_person_cache = await deleteExpiredCacheBatched(
    client,
    "recommendation_person_cache",
    PERSON_CACHE_CLEANUP_SQL,
    { batchSize, maxBatches },
  );
  return results;
}

export async function runCleanup(client, cacheOptions = {}) {
  for (const statement of CLEANUP_STATEMENTS) {
    const result = await client.query(statement);
    console.log(JSON.stringify({ event: "cleanup", rows: result.rowCount }));
  }
  return cleanupExpiredCaches(client, cacheOptions);
}

export const MAX_DAILY_MAINTENANCE_ATTEMPTS = 3;

export function shouldAttemptMaintenance({ scheduled, status, attempts = 0, maxAttempts = MAX_DAILY_MAINTENANCE_ATTEMPTS }) {
  if (!scheduled) return false;
  if (status === "succeeded" || status === "failed") return false;
  return attempts < maxAttempts;
}

export async function runMaintenance(runDate, settings = getMaintenanceSettings()) {
  const client = new pg.Client({ connectionString: settings.connectionString, application_name: "kino-api-maintenance" });
  await client.connect();
  const locked = (await client.query("SELECT pg_try_advisory_lock(hashtext($1)) AS locked", [JOB_NAME])).rows[0]?.locked;
  if (!locked) {
    await client.end();
    console.log(JSON.stringify({ event: "maintenance_skipped", reason: "already_running" }));
    return false;
  }

  const date = runDate ?? localClock(settings.timeZone).date;
  try {
    await client.query(
      `INSERT INTO scheduled_job_runs (job_name,run_date,status,started_at)
       VALUES ($1,$2,'running',NOW())
       ON CONFLICT (job_name,run_date) DO UPDATE SET
         status='running',started_at=NOW(),finished_at=NULL,error_message=NULL`,
      [JOB_NAME, date],
    );
    await runCleanup(client);
    await resetExpiredIntroDb(client);
    await resetOmdbRateLimited(client);

    const lastBackup = await latestBackupMtime(settings.backupDir);
    if (backupIsDue(lastBackup, Date.now(), settings.backupIntervalDays)) {
      await createBackupAtomically({
        backupDir: settings.backupDir,
        connectionString: settings.connectionString,
      });
      await pruneBackups(settings.backupDir, {
        retentionDays: settings.retentionDays,
        retentionCount: settings.retentionCount,
      });
    } else {
      const nextDue = new Date(lastBackup + settings.backupIntervalDays * 86_400_000).toISOString();
      console.log(JSON.stringify({ event: "backup_skipped", lastBackup: new Date(lastBackup).toISOString(), nextDue }));
    }
    await client.query(
      "UPDATE scheduled_job_runs SET status='succeeded',finished_at=NOW() WHERE job_name=$1 AND run_date=$2",
      [JOB_NAME, date],
    );
    return true;
  } catch (cause) {
    await client.query(
      "UPDATE scheduled_job_runs SET status='failed',finished_at=NOW(),error_message=$3 WHERE job_name=$1 AND run_date=$2",
      [JOB_NAME, date, String(cause).slice(0, 2000)],
    ).catch(() => undefined);
    throw cause;
  } finally {
    await client.query("SELECT pg_advisory_unlock(hashtext($1))", [JOB_NAME]).catch(() => undefined);
    await client.end();
  }
}

async function jobRunStatus(connectionString, runDate) {
  const client = new pg.Client({ connectionString, application_name: "kino-api-maintenance-scheduler" });
  await client.connect();
  try {
    const result = await client.query(
      "SELECT status FROM scheduled_job_runs WHERE job_name=$1 AND run_date=$2",
      [JOB_NAME, runDate],
    );
    return result.rows[0]?.status ?? null;
  } finally {
    await client.end();
  }
}

export async function daemon(settings = getMaintenanceSettings(), { sleep = (ms) => new Promise((resolvePromise) => setTimeout(resolvePromise, ms)) } = {}) {
  console.log(JSON.stringify({
    event: "maintenance_scheduler_started",
    runAt: settings.runAt,
    timeZone: settings.timeZone,
    enabled: settings.enabled,
  }));
  const loggedFailureDates = new Set();
  const attemptsByDate = new Map();
  while (true) {
    try {
      await exportMetrics(settings.metricsPath);
    } catch (err) {
      console.warn("[maintenance] metrics export failed", err?.message);
    }

    if (!settings.enabled) {
      await sleep(60_000);
      continue;
    }

    const clock = localClock(settings.timeZone);
    const scheduled = clock.hour > settings.runHour || (clock.hour === settings.runHour && clock.minute >= settings.runMinute);
    if (scheduled) {
      let status = null;
      try {
        status = await jobRunStatus(settings.connectionString, clock.date);
      } catch (err) {
        console.warn("[maintenance] failed to read job status", err?.message);
      }
      const attempts = attemptsByDate.get(clock.date) ?? 0;
      if (shouldAttemptMaintenance({ scheduled, status, attempts })) {
        attemptsByDate.set(clock.date, attempts + 1);
        try {
          await runMaintenance(clock.date, settings);
        } catch (cause) {
          console.error(cause);
        }
      } else if (status === "failed" && !loggedFailureDates.has(clock.date)) {
        loggedFailureDates.add(clock.date);
        console.warn(JSON.stringify({ event: "maintenance_skipped", reason: "already_failed_today", runDate: clock.date }));
      } else if (
        scheduled
        && status !== "failed"
        && !loggedFailureDates.has(clock.date)
        && !shouldAttemptMaintenance({ scheduled, status, attempts })
      ) {
        loggedFailureDates.add(clock.date);
        console.warn(JSON.stringify({ event: "maintenance_skipped", reason: "retry_limit_reached", runDate: clock.date }));
      }
    }
    await sleep(60_000);
  }
}

const invokedPath = process.argv[1] ? resolve(process.argv[1]) : null;
if (invokedPath === fileURLToPath(import.meta.url)) {
  const daemonMode = process.argv.includes("--daemon");
  if (daemonMode) {
    await daemon();
  } else {
    const settings = getMaintenanceSettings();
    await runMaintenance(localClock(settings.timeZone).date, settings);
  }
}
