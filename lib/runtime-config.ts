import { isPlaceholderSecret, isPlaceholderUrl } from "./secret-validation";
import { isTelegramAuthEnabled } from "./telegram-oidc";

export interface RuntimeConfigCheck {
  valid: boolean;
  issues: string[];
}

type ConfigEnv = Record<string, string | undefined>;

export function checkRuntimeConfig(env: ConfigEnv = process.env): RuntimeConfigCheck {
  const issues: string[] = [];
  if (!env.DATABASE_URL) issues.push("DATABASE_URL is missing");
  if (env.NODE_ENV === "production") {
    const allowInsecureHttp = env.ALLOW_INSECURE_HTTP === "true";
    if (env.DISABLE_API_AUTH === "true") issues.push("API authentication is disabled");
    if (!allowInsecureHttp && env.COOKIE_SECURE !== "true") issues.push("secure session cookies are disabled");
    const publicUrl = env.PUBLIC_BASE_URL;
    if (!publicUrl) issues.push("PUBLIC_BASE_URL is missing");
    else {
      try {
        const parsed = new URL(publicUrl);
        if (isPlaceholderUrl(publicUrl)) issues.push("PUBLIC_BASE_URL is a placeholder");
        if (!allowInsecureHttp && parsed.protocol !== "https:") issues.push("PUBLIC_BASE_URL must use HTTPS");
      } catch {
        issues.push("PUBLIC_BASE_URL is invalid");
      }
    }
    if (isTelegramAuthEnabled(env)) {
      if (!env.TELEGRAM_OIDC_CLIENT_ID?.trim()) issues.push("TELEGRAM_OIDC_CLIENT_ID is missing");
      else if (isPlaceholderSecret(env.TELEGRAM_OIDC_CLIENT_ID)) issues.push("TELEGRAM_OIDC_CLIENT_ID is a placeholder");
      if (!env.TELEGRAM_OIDC_CLIENT_SECRET?.trim()) issues.push("TELEGRAM_OIDC_CLIENT_SECRET is missing");
      else if (isPlaceholderSecret(env.TELEGRAM_OIDC_CLIENT_SECRET)) issues.push("TELEGRAM_OIDC_CLIENT_SECRET is a placeholder");
    }
    if (env.LAZY_CACHE_ENABLED !== "false") {
      if (!env.KP_API_KEY) issues.push("KP_API_KEY is missing while lazy cache is enabled");
      if (!env.INTRODB_API_KEYS) issues.push("INTRODB_API_KEYS is missing while lazy cache is enabled");
    }
    const apiKeys = (env.API_KEYS ?? "")
      .split(",")
      .map((key) => key.trim())
      .filter(Boolean);
    if (apiKeys.length === 0 || apiKeys.some(isPlaceholderSecret)) {
      issues.push("API_KEYS is missing or contains a placeholder");
    }
    if (env.SYNC_SERVER_ENABLED === "true" && isPlaceholderSecret(env.SYNC_API_KEY)) {
      issues.push("SYNC_API_KEY is missing or a placeholder");
    }
    if (env.CATALOG_SYNC_SERVER_ENABLED === "true" && isPlaceholderSecret(env.CATALOG_SYNC_EXPORT_KEY)) {
      issues.push("CATALOG_SYNC_EXPORT_KEY is missing or a placeholder");
    }
    if (
      env.CATALOG_SYNC_ENABLED === "true"
      && (env.CATALOG_SYNC_ROLE ?? "").trim().toLowerCase() === "import"
      && isPlaceholderSecret(env.CATALOG_SYNC_SOURCE_KEY)
    ) {
      issues.push("CATALOG_SYNC_SOURCE_KEY is missing or a placeholder");
    }
    if (env.DATABASE_URL?.includes("replace-with")) {
      issues.push("DATABASE_URL contains a placeholder");
    }
  }
  return { valid: issues.length === 0, issues };
}
