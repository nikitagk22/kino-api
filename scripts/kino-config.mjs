// Единая загрузка config/kino.yml для служебных Node-скриптов
// (migrate, maintenance, public-dump, export-metrics).
//
// В отличие от API, эти процессы не перечитывают файл на лету: они запускаются
// по расписанию/при старте контейнера. Значения из YAML имеют приоритет над
// ENV; отсутствующий в YAML ключ оставляет ENV без изменений.

import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { parse } from "yaml";

const DEFAULT_PATHS = ["config/kino.yml", "/app/config/kino.yml", "/etc/kino/kino.yml"];
const DEFAULT_ENV_PATHS = ["config/defaults.env", "/app/defaults.env", "/etc/kino/defaults.env"];
const ENV_PATTERN = /\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}/g;

const ENV_MAP = {
  "app.public_url": "PUBLIC_BASE_URL",
  "database.host": "DB_HOST",
  "database.port": "DB_PORT",
  "database.user": "DB_USER",
  "database.password": "DB_PASSWORD",
  "database.name": "DB_NAME",
  "database.pool_max": "DB_POOL_MAX",
  "telegram.auth_enabled": "TELEGRAM_AUTH_ENABLED",
  "telegram.oidc_client_id": "TELEGRAM_OIDC_CLIENT_ID",
  "telegram.oidc_client_secret": "TELEGRAM_OIDC_CLIENT_SECRET",
  "maintenance.enabled": "MAINTENANCE_ENABLED",
  "maintenance.run_at": "MAINTENANCE_RUN_AT",
  "maintenance.timezone": "MAINTENANCE_TIMEZONE",
  "maintenance.backup_retention_days": "BACKUP_RETENTION_DAYS",
  "maintenance.backup_retention_count": "BACKUP_RETENTION_COUNT",
  "maintenance.backup_interval_days": "BACKUP_INTERVAL_DAYS",
  "public_dump.enabled": "PUBLIC_DUMP_ENABLED",
  "public_dump.interval_days": "PUBLIC_DUMP_INTERVAL_DAYS",
  "public_dump.retry_hours": "PUBLIC_DUMP_RETRY_HOURS",
  "public_dump.run_at": "PUBLIC_DUMP_RUN_AT",
  "public_dump.timezone": "PUBLIC_DUMP_TIMEZONE",
  "public_dump.dir": "PUBLIC_DUMP_DIR",
  "public_dump.tables": "PUBLIC_DUMP_TABLES",
  "public_dump.publish_mode": "PUBLIC_DUMP_PUBLISH_MODE",
  "public_dump.remote_user": "PUBLIC_DUMP_REMOTE_USER",
  "public_dump.remote_host": "PUBLIC_DUMP_REMOTE_HOST",
  "public_dump.remote_dir": "PUBLIC_DUMP_REMOTE_DIR",
  "public_dump.remote_staging": "PUBLIC_DUMP_REMOTE_STAGING",
  "public_dump.retention_count": "PUBLIC_DUMP_RETENTION_COUNT",
  "public_dump.keep_local": "PUBLIC_DUMP_KEEP_LOCAL",
  "public_dump.url": "PUBLIC_DUMP_URL",
  "public_dump.manifest_url": "PUBLIC_DUMP_MANIFEST_URL",
  "public_dump.updates_url": "PUBLIC_DUMP_UPDATES_URL",
  "sources.catalog_sync.export_dir": "CATALOG_SYNC_EXPORT_DIR",
};

function isRecord(value) {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function scalar(value) {
  if (value === null || value === undefined) return undefined;
  if (typeof value === "string") return value;
  if (typeof value === "number") return String(value);
  if (typeof value === "boolean") return value ? "true" : "false";
  if (Array.isArray(value)) {
    return value.map(scalar).filter((item) => item !== undefined).join(",");
  }
  return undefined;
}

function getPath(data, path) {
  let current = data;
  for (const part of path.split(".")) {
    if (!isRecord(current) || !(part in current)) return undefined;
    current = current[part];
  }
  return current;
}

function expand(value, env, warnings) {
  if (typeof value === "string") {
    return value.replace(ENV_PATTERN, (_match, name, fallback) => {
      const current = env[name];
      if (current !== undefined && current !== "") return current;
      if (fallback !== undefined) return fallback;
      warnings.push(`не задано значение для \${${name}}`);
      return "";
    });
  }
  if (Array.isArray(value)) return value.map((item) => expand(item, env, warnings));
  if (isRecord(value)) {
    return Object.fromEntries(
      Object.entries(value).map(([key, item]) => [key, expand(item, env, warnings)]),
    );
  }
  return value;
}

export function findConfigPath(explicit) {
  const candidates = [];
  if (explicit) candidates.push(explicit);
  if (process.env.KINO_CONFIG_FILE) candidates.push(process.env.KINO_CONFIG_FILE);
  candidates.push(...DEFAULT_PATHS);
  const seen = new Set();
  for (const candidate of candidates) {
    const path = resolve(candidate);
    if (seen.has(path)) continue;
    seen.add(path);
    if (existsSync(path)) return path;
  }
  return null;
}

export function findDefaultsPath(explicit) {
  const candidates = [];
  if (explicit) candidates.push(explicit);
  if (process.env.KINO_DEFAULTS_FILE) candidates.push(process.env.KINO_DEFAULTS_FILE);
  candidates.push(...DEFAULT_ENV_PATHS);
  const seen = new Set();
  for (const candidate of candidates) {
    const path = resolve(candidate);
    if (seen.has(path)) continue;
    seen.add(path);
    if (existsSync(path)) return path;
  }
  return null;
}

export function loadDefaults(explicit) {
  const path = findDefaultsPath(explicit);
  if (!path) return {};
  const values = {};
  for (const raw of readFileSync(path, "utf8").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#") || !line.includes("=")) continue;
    const index = line.indexOf("=");
    const key = line.slice(0, index).trim();
    if (key) values[key] = line.slice(index + 1).trim();
  }
  return values;
}

function applyDefaults(defaults, skip) {
  for (const [key, value] of Object.entries(defaults)) {
    if (skip.has(key) || process.env[key] !== undefined) continue;
    process.env[key] = value;
  }
}

function ensureDatabaseUrl() {
  if (process.env.DATABASE_URL) return;
  const host = process.env.DB_HOST;
  const name = process.env.DB_NAME;
  const user = process.env.DB_USER;
  const password = process.env.DB_PASSWORD;
  const port = process.env.DB_PORT ?? "5432";
  if (host && name && user !== undefined) {
    const auth = encodeURIComponent(user) + (password ? `:${encodeURIComponent(password)}` : "");
    process.env.DATABASE_URL = `postgresql://${auth}@${host}:${port}/${name}`;
  }
}

export function loadKinoConfigForScripts(explicit) {
  if (process.env.KINO_CONFIG_DISABLE === "1") return null;
  const defaults = loadDefaults();
  const path = findConfigPath(explicit);
  if (!path) {
    applyDefaults(defaults, new Set());
    ensureDatabaseUrl();
    return null;
  }
  const data = parse(readFileSync(path, "utf8"));
  if (data !== null && data !== undefined && !isRecord(data)) {
    throw new Error(`kino.yml: корень файла должен быть объектом (${path})`);
  }
  if (data?.version !== undefined && data.version !== 1) {
    throw new Error(`kino.yml: поддерживается version=1, получено ${data.version}`);
  }
  const warnings = [];
  const expanded = expand(data ?? {}, { ...defaults, ...process.env }, warnings);
  const applied = {};
  for (const [configPath, envKey] of Object.entries(ENV_MAP)) {
    const value = scalar(getPath(expanded, configPath));
    if (value !== undefined) applied[envKey] = value;
  }

  const host = applied.DB_HOST;
  const name = applied.DB_NAME;
  const user = applied.DB_USER;
  const password = applied.DB_PASSWORD;
  const port = applied.DB_PORT ?? "5432";
  if (host && name && user !== undefined) {
    const auth = encodeURIComponent(user) + (password ? `:${encodeURIComponent(password)}` : "");
    applied.DATABASE_URL = `postgresql://${auth}@${host}:${port}/${name}`;
  }

  if (isRecord(expanded.env)) {
    for (const [key, value] of Object.entries(expanded.env)) {
      const item = scalar(value);
      if (item !== undefined) applied[key] = item;
    }
  }

  applyDefaults(defaults, new Set(Object.keys(applied)));
  for (const [key, value] of Object.entries(applied)) process.env[key] = value;
  ensureDatabaseUrl();

  for (const warning of warnings) console.warn(`[config] ${warning}`);
  console.info(`[config] loaded ${path} (${Object.keys(applied).length} keys)`);
  return { path, applied, warnings };
}

// Служебные скрипты импортируют модуль ради side effect.
loadKinoConfigForScripts();
