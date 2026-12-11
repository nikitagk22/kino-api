import { isPlaceholderSecret } from "./secret-validation";

export interface RuntimeConfigCheck {
  valid: boolean;
  issues: string[];
}

export function checkRuntimeConfig(): RuntimeConfigCheck {
  const issues: string[] = [];
  if (!process.env.DATABASE_URL) issues.push("DATABASE_URL is missing");
  if (process.env.NODE_ENV === "production") {
    const allowInsecureHttp = process.env.ALLOW_INSECURE_HTTP === "true";
    if (process.env.DISABLE_API_AUTH === "true") issues.push("API authentication is disabled");
    if (!allowInsecureHttp && process.env.COOKIE_SECURE !== "true") issues.push("secure session cookies are disabled");
    const publicUrl = process.env.PUBLIC_BASE_URL;
    if (!publicUrl) issues.push("PUBLIC_BASE_URL is missing");
    else {
      try { if (!allowInsecureHttp && new URL(publicUrl).protocol !== "https:") issues.push("PUBLIC_BASE_URL must use HTTPS"); }
      catch { issues.push("PUBLIC_BASE_URL is invalid"); }
    }
    if (!process.env.TELEGRAM_BOT_USERNAME) issues.push("TELEGRAM_BOT_USERNAME is missing");
    if (process.env.LAZY_CACHE_ENABLED !== "false") {
      if (!process.env.KP_API_KEY) issues.push("KP_API_KEY is missing while lazy cache is enabled");
      if (!process.env.INTRODB_API_KEYS) issues.push("INTRODB_API_KEYS is missing while lazy cache is enabled");
    }
    const apiKeys = (process.env.API_KEYS ?? "")
      .split(",")
      .map((key) => key.trim())
      .filter(Boolean);
    if (apiKeys.length === 0 || apiKeys.some(isPlaceholderSecret)) {
      issues.push("API_KEYS is missing or contains a placeholder");
    }
    if (process.env.SYNC_SERVER_ENABLED === "true" && isPlaceholderSecret(process.env.SYNC_API_KEY)) {
      issues.push("SYNC_API_KEY is missing or a placeholder");
    }
    if (process.env.CATALOG_SYNC_SERVER_ENABLED === "true" && isPlaceholderSecret(process.env.CATALOG_SYNC_EXPORT_KEY)) {
      issues.push("CATALOG_SYNC_EXPORT_KEY is missing or a placeholder");
    }
    if (
      process.env.CATALOG_SYNC_ENABLED === "true"
      && (process.env.CATALOG_SYNC_ROLE ?? "").trim().toLowerCase() === "import"
      && isPlaceholderSecret(process.env.CATALOG_SYNC_SOURCE_KEY)
    ) {
      issues.push("CATALOG_SYNC_SOURCE_KEY is missing or a placeholder");
    }
    if (process.env.DATABASE_URL?.includes("replace-with")) {
      issues.push("DATABASE_URL contains a placeholder");
    }
  }
  return { valid: issues.length === 0, issues };
}
