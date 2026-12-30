import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { parse } from "yaml";
import {
  buildKinoConfigEnv,
  getLoadedKinoConfig,
  loadKinoConfig,
  loadKinoDefaults,
  resetKinoConfigForTests,
  startKinoConfigWatcher,
} from "../lib/kino-config";

let directory: string;

beforeEach(() => {
  directory = mkdtempSync(join(tmpdir(), "kino-config-"));
  resetKinoConfigForTests();
});

afterEach(() => {
  resetKinoConfigForTests();
  vi.useRealTimers();
  vi.unstubAllEnvs();
  rmSync(directory, { recursive: true, force: true });
});

function write(name: string, content: string): string {
  const path = join(directory, name);
  writeFileSync(path, content);
  return path;
}

describe("kino config", () => {
  it("maps structured values to environment names", () => {
    const { applied } = buildKinoConfigEnv({
      app: { public_url: "https://config.example", api: { rate_limit_per_second: 12, keys: ["a", "b"], cache_epoch: 7 } },
      database: { host: "db", port: 5432, user: "postgres", password: "p@ss", name: "movies" },
      providers: { kinopoisk: { api_key: "kp" } },
      env: { CUSTOM_SETTING: 42 },
    });
    expect(applied.PUBLIC_BASE_URL).toBe("https://config.example");
    expect(applied.API_RATE_LIMIT_PER_SECOND).toBe("12");
    expect(applied.CACHE_EPOCH).toBe("7");
    expect(applied.API_KEYS).toBe("a,b");
    expect(applied.KP_API_KEY).toBe("kp");
    expect(applied.CUSTOM_SETTING).toBe("42");
    expect(applied.DATABASE_URL).toBe("postgresql://postgres:p%40ss@db:5432/movies");
  });

  it("prefers YAML over the existing environment", () => {
    vi.stubEnv("PUBLIC_BASE_URL", "https://env.example");
    vi.stubEnv("API_RATE_LIMIT_PER_SECOND", "8");
    const path = write(
      "kino.yml",
      "version: 1\napp:\n  public_url: https://config.example\n  api:\n    rate_limit_per_second: 12\n",
    );
    const result = loadKinoConfig(path);
    expect(result.config?.path).toBe(path);
    expect(process.env.PUBLIC_BASE_URL).toBe("https://config.example");
    expect(process.env.API_RATE_LIMIT_PER_SECOND).toBe("12");
  });

  it("expands environment variables and defaults", () => {
    vi.stubEnv("DB_PASSWORD", "secret");
    vi.stubEnv("PUBLIC_BASE_URL", "https://env.example");
    const path = write(
      "kino.yml",
      [
        "version: 1",
        "app:",
        '  public_url: "${PUBLIC_BASE_URL}"',
        '  api:',
        '    keys:',
        '      - "${API_KEY:-fallback}"',
        "database:",
        "  host: db",
        "  user: postgres",
        '  password: "${DB_PASSWORD}"',
        "  name: movies",
        "",
      ].join("\n"),
    );
    loadKinoConfig(path);
    expect(process.env.API_KEYS).toBe("fallback");
    expect(process.env.DATABASE_URL).toBe("postgresql://postgres:secret@db:5432/movies");
  });

  it("returns null when the file is absent", () => {
    const result = loadKinoConfig(join(directory, "missing.yml"));
    expect(result.config).toBeNull();
    expect(result.applied).toEqual({});
  });

  it("restores a previous env value when a key is removed from YAML", () => {
    vi.stubEnv("PUBLIC_BASE_URL", "https://env.example");
    const path = write("kino.yml", "version: 1\napp:\n  public_url: https://config.example\n");
    loadKinoConfig(path);
    expect(process.env.PUBLIC_BASE_URL).toBe("https://config.example");
    write("kino.yml", "version: 1\n");
    loadKinoConfig(path);
    expect(process.env.PUBLIC_BASE_URL).toBe("https://env.example");
  });

  it("parses the public example without secrets", () => {
    const path = resolve(process.cwd(), "config/kino.example.yml");
    const data = parse(readFileSync(path, "utf8"));
    const { applied } = buildKinoConfigEnv(data, {
      ...process.env,
      DB_PASSWORD: "test-password",
      API_KEYS: "test-key",
    });
    expect(applied.DB_HOST).toBe("db");
    expect(applied.DB_NAME).toBe("movies");
    expect(applied.API_KEYS).toBe("test-key");
    expect(applied.KP_API_KEY).toBeDefined();
    expect(applied.TELEGRAM_AUTH_ENABLED).toBeDefined();
    expect(applied.TELEGRAM_OIDC_CLIENT_ID).toBeDefined();
    expect(applied.TELEGRAM_OIDC_CLIENT_SECRET).toBeDefined();
    expect(applied.CATALOG_SYNC_SERVER_ENABLED).toBe("false");
    expect(applied.CACHE_EPOCH).toBe("1");
  });

  it("provides safe defaults for missing settings", () => {
    const defaults = loadKinoDefaults();
    expect(defaults.DB_HOST).toBe("localhost");
    expect(defaults.DB_PASSWORD).toBe("");
    expect(defaults.API_KEYS).toBe("");
    expect(defaults.UPDATER_RUN_AT).toBe("00:00");
    expect(defaults.PUBLIC_DUMP_ENABLED).toBe("false");
  });

  it("uses the pre-YAML baseline when literal values become interpolations", () => {
    vi.stubEnv("PUBLIC_BASE_URL", "https://env.example");
    const path = write("kino.yml", "version: 1\napp:\n  public_url: https://literal.example\n");
    loadKinoConfig(path);
    expect(process.env.PUBLIC_BASE_URL).toBe("https://literal.example");
    write("kino.yml", "version: 1\napp:\n  public_url: \"${PUBLIC_BASE_URL}\"\n");
    loadKinoConfig(path);
    expect(process.env.PUBLIC_BASE_URL).toBe("https://env.example");
    write("kino.yml", "version: 1\napp:\n  public_url: https://literal.example\n");
    loadKinoConfig(path);
    write("kino.yml", "version: 1\napp:\n  public_url: \"${PUBLIC_BASE_URL:-https://fallback.example}\"\n");
    loadKinoConfig(path);
    expect(process.env.PUBLIC_BASE_URL).toBe("https://env.example");
  });

  it("does not fall back to default paths for a missing explicit path", () => {
    const configured = write("configured.yml", "version: 1\napp:\n  public_url: https://configured.example\n");
    vi.stubEnv("KINO_CONFIG_FILE", configured);
    const result = loadKinoConfig(join(directory, "missing.yml"));
    expect(result.config).toBeNull();
    expect(process.env.PUBLIC_BASE_URL).not.toBe("https://configured.example");
  });

  it("does not fall back to default paths for a missing KINO_CONFIG_FILE", () => {
    write("kino.yml", "version: 1\napp:\n  public_url: https://default.example\n");
    const previousCwd = process.cwd();
    process.chdir(directory);
    vi.stubEnv("KINO_CONFIG_FILE", join(directory, "missing.yml"));
    try {
      const result = loadKinoConfig();
      expect(result.config).toBeNull();
      expect(process.env.PUBLIC_BASE_URL).not.toBe("https://default.example");
    } finally {
      process.chdir(previousCwd);
    }
  });

  it("keeps current values when the watched config file is removed", () => {
    vi.useFakeTimers();
    const path = write("kino.yml", "version: 1\napp:\n  public_url: https://config.example\n");
    vi.stubEnv("KINO_CONFIG_FILE", path);
    startKinoConfigWatcher();
    expect(process.env.PUBLIC_BASE_URL).toBe("https://config.example");
    rmSync(path);
    vi.advanceTimersByTime(10_000);
    vi.advanceTimersByTime(10_000);
    expect(process.env.PUBLIC_BASE_URL).toBe("https://config.example");
    expect(getLoadedKinoConfig()?.path).toBe(path);
  });

  it("rejects an unsafe config reload in production without applying it", () => {
    const productionEnv = {
      NODE_ENV: "production",
      DATABASE_URL: "postgresql://user:pass@db:5432/movies",
      DISABLE_API_AUTH: "false",
      COOKIE_SECURE: "true",
      ALLOW_INSECURE_HTTP: "false",
      PUBLIC_BASE_URL: "https://api.example.com",
      TELEGRAM_OIDC_CLIENT_ID: "123456789",
      TELEGRAM_OIDC_CLIENT_SECRET: "configured-oidc-secret",
      KP_API_KEY: "configured",
      INTRODB_API_KEYS: "configured",
      API_KEYS: "configured-master-key",
      LAZY_CACHE_ENABLED: "false",
    };
    for (const [key, value] of Object.entries(productionEnv)) vi.stubEnv(key, value);
    const path = write("kino.yml", "version: 1\napp:\n  api:\n    rate_limit_per_second: 9\n");
    loadKinoConfig(path);
    expect(process.env.API_RATE_LIMIT_PER_SECOND).toBe("9");
    const previous = getLoadedKinoConfig();

    write("kino.yml", "version: 1\napp:\n  api:\n    disable_auth: true\n");
    expect(() => loadKinoConfig(path)).toThrow(/API authentication is disabled/);
    expect(process.env.DISABLE_API_AUTH).toBe("false");
    expect(process.env.API_RATE_LIMIT_PER_SECOND).toBe("9");
    expect(getLoadedKinoConfig()).toBe(previous);

    write("kino.yml", "version: 1\napp:\n  public_url: https://example.com\n");
    expect(() => loadKinoConfig(path)).toThrow(/PUBLIC_BASE_URL is a placeholder/);
    expect(process.env.PUBLIC_BASE_URL).toBe("https://api.example.com");
  });

  it("covers every key from the environment example", () => {
    const example = readFileSync(resolve(process.cwd(), ".env.example"), "utf8");
    const expected = new Set<string>();
    for (const raw of example.split(/\r?\n/)) {
      const line = raw.trim();
      if (!line || line.startsWith("#") || !line.includes("=")) continue;
      expected.add(line.slice(0, line.indexOf("=")).trim());
    }
    const defaults = loadKinoDefaults();
    expect([...expected].filter((key) => !(key in defaults))).toEqual([]);
  });
});
