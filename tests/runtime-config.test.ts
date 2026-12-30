import { afterEach, describe, expect, it } from "vitest";
import { checkRuntimeConfig } from "../lib/runtime-config";

const original = { ...process.env };
afterEach(() => {
  for (const key of Object.keys(process.env)) if (!(key in original)) delete process.env[key];
  Object.assign(process.env, original);
});

describe("production configuration", () => {
  it("accepts a secure production setup", () => {
    Object.assign(process.env, {
      NODE_ENV: "production", DATABASE_URL: "postgresql://db/movies", DISABLE_API_AUTH: "false",
      COOKIE_SECURE: "true", PUBLIC_BASE_URL: "https://api.example.com", TELEGRAM_OIDC_CLIENT_ID: "123456789", TELEGRAM_OIDC_CLIENT_SECRET: "configured-oidc-secret",
      KP_API_KEY: "configured", INTRODB_API_KEYS: "configured", API_KEYS: "configured-master-key",
    });
    expect(checkRuntimeConfig()).toEqual({ valid: true, issues: [] });
  });

  it("rejects insecure production defaults", () => {
    Object.assign(process.env, { NODE_ENV: "production", DATABASE_URL: "postgresql://db/movies", DISABLE_API_AUTH: "true", COOKIE_SECURE: "false", PUBLIC_BASE_URL: "http://localhost:3000", LAZY_CACHE_ENABLED: "true" });
    delete process.env.TELEGRAM_OIDC_CLIENT_ID;
    delete process.env.TELEGRAM_OIDC_CLIENT_SECRET;
    delete process.env.KP_API_KEY;
    delete process.env.INTRODB_API_KEYS;
    const result = checkRuntimeConfig();
    expect(result.valid).toBe(false);
    expect(result.issues).toContain("API authentication is disabled");
    expect(result.issues).toContain("PUBLIC_BASE_URL must use HTTPS");
    expect(result.issues).toContain("TELEGRAM_OIDC_CLIENT_ID is missing");
    expect(result.issues).toContain("TELEGRAM_OIDC_CLIENT_SECRET is missing");
    expect(result.issues).toContain("KP_API_KEY is missing while lazy cache is enabled");
    expect(result.issues).toContain("INTRODB_API_KEYS is missing while lazy cache is enabled");
  });

  it("allows an explicitly configured trusted LAN deployment", () => {
    Object.assign(process.env, {
      NODE_ENV: "production", DATABASE_URL: "postgresql://db/movies", DISABLE_API_AUTH: "false",
      COOKIE_SECURE: "false", ALLOW_INSECURE_HTTP: "true", PUBLIC_BASE_URL: "http://192.168.1.10:3000",
      TELEGRAM_OIDC_CLIENT_ID: "123456789", TELEGRAM_OIDC_CLIENT_SECRET: "configured-oidc-secret", KP_API_KEY: "configured", INTRODB_API_KEYS: "configured",
      API_KEYS: "configured-master-key",
    });
    expect(checkRuntimeConfig()).toEqual({ valid: true, issues: [] });
  });

  it("rejects placeholder service secrets", () => {
    Object.assign(process.env, {
      NODE_ENV: "production", DATABASE_URL: "postgresql://replace-with:password@db/movies", DISABLE_API_AUTH: "false",
      COOKIE_SECURE: "true", PUBLIC_BASE_URL: "https://api.example.com",
      TELEGRAM_OIDC_CLIENT_ID: "replace-with-telegram-oidc-client-id",
      TELEGRAM_OIDC_CLIENT_SECRET: "replace-with-telegram-oidc-client-secret",
      KP_API_KEY: "configured", INTRODB_API_KEYS: "configured",
      API_KEYS: "replace-with-a-long-random-key",
      SYNC_SERVER_ENABLED: "true", SYNC_API_KEY: "replace-with-sync-api-key",
      CATALOG_SYNC_SERVER_ENABLED: "true", CATALOG_SYNC_EXPORT_KEY: "replace-with-catalog-sync-key",
      CATALOG_SYNC_ENABLED: "true", CATALOG_SYNC_ROLE: "import", CATALOG_SYNC_SOURCE_KEY: "replace-with-catalog-sync-key",
    });
    const result = checkRuntimeConfig();
    expect(result.valid).toBe(false);
    expect(result.issues).toContain("DATABASE_URL contains a placeholder");
    expect(result.issues).toContain("TELEGRAM_OIDC_CLIENT_ID is a placeholder");
    expect(result.issues).toContain("TELEGRAM_OIDC_CLIENT_SECRET is a placeholder");
    expect(result.issues).toContain("API_KEYS is missing or contains a placeholder");
    expect(result.issues).toContain("SYNC_API_KEY is missing or a placeholder");
    expect(result.issues).toContain("CATALOG_SYNC_EXPORT_KEY is missing or a placeholder");
    expect(result.issues).toContain("CATALOG_SYNC_SOURCE_KEY is missing or a placeholder");
  });

  it("rejects placeholder public URL and OIDC credentials in production", () => {
    Object.assign(process.env, {
      NODE_ENV: "production", DATABASE_URL: "postgresql://db/movies", DISABLE_API_AUTH: "false",
      COOKIE_SECURE: "true", PUBLIC_BASE_URL: "https://example.com",
      TELEGRAM_OIDC_CLIENT_ID: "replace-with-telegram-oidc-client-id",
      TELEGRAM_OIDC_CLIENT_SECRET: "replace-with-telegram-oidc-client-secret",
      KP_API_KEY: "configured", INTRODB_API_KEYS: "configured", API_KEYS: "configured-master-key",
      LAZY_CACHE_ENABLED: "false",
    });
    const result = checkRuntimeConfig();
    expect(result.valid).toBe(false);
    expect(result.issues).toContain("PUBLIC_BASE_URL is a placeholder");
    expect(result.issues).toContain("TELEGRAM_OIDC_CLIENT_ID is a placeholder");
    expect(result.issues).toContain("TELEGRAM_OIDC_CLIENT_SECRET is a placeholder");
  });

  it("allows disabling Telegram login for a static API key deployment", () => {
    const result = checkRuntimeConfig({
      NODE_ENV: "production",
      DATABASE_URL: "postgresql://db/movies",
      DISABLE_API_AUTH: "false",
      COOKIE_SECURE: "true",
      PUBLIC_BASE_URL: "https://api.example.com",
      TELEGRAM_AUTH_ENABLED: "false",
      TELEGRAM_OIDC_CLIENT_ID: "",
      TELEGRAM_OIDC_CLIENT_SECRET: "",
      KP_API_KEY: "configured",
      INTRODB_API_KEYS: "configured",
      API_KEYS: "configured-master-key",
      LAZY_CACHE_ENABLED: "false",
    });
    expect(result).toEqual({ valid: true, issues: [] });
    const noKey = checkRuntimeConfig({
      NODE_ENV: "production",
      DATABASE_URL: "postgresql://db/movies",
      DISABLE_API_AUTH: "false",
      COOKIE_SECURE: "true",
      PUBLIC_BASE_URL: "https://api.example.com",
      TELEGRAM_AUTH_ENABLED: "false",
      API_KEYS: "",
      LAZY_CACHE_ENABLED: "false",
    });
    expect(noKey.issues).toContain("API_KEYS is missing or contains a placeholder");
  });

  it("validates a candidate environment without touching process.env", () => {
    const result = checkRuntimeConfig({
      NODE_ENV: "production",
      DATABASE_URL: "postgresql://db/movies",
      DISABLE_API_AUTH: "false",
      COOKIE_SECURE: "true",
      PUBLIC_BASE_URL: "https://api.example.com",
      TELEGRAM_OIDC_CLIENT_ID: "123456789", TELEGRAM_OIDC_CLIENT_SECRET: "configured-oidc-secret",
      KP_API_KEY: "configured",
      INTRODB_API_KEYS: "configured",
      API_KEYS: "configured-master-key",
      LAZY_CACHE_ENABLED: "false",
    });
    expect(result).toEqual({ valid: true, issues: [] });
  });
});
