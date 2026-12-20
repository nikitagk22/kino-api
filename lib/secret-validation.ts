const PLACEHOLDER_PATTERNS = [
  /^replace-with-/i,
  /^change[-_]?me$/i,
  /^your[-_]/i,
  /^<[^>]+>$/,
];

const PLACEHOLDER_HOSTS = new Set([
  "example.com",
  "www.example.com",
  "example.org",
  "www.example.org",
  "example.net",
  "www.example.net",
]);

export function isPlaceholderSecret(value: string | null | undefined): boolean {
  const text = (value ?? "").trim();
  if (!text) return true;
  return PLACEHOLDER_PATTERNS.some((pattern) => pattern.test(text));
}

export function isPlaceholderUrl(value: string | null | undefined): boolean {
  const text = (value ?? "").trim();
  if (!text) return false;
  try {
    const url = new URL(text);
    return PLACEHOLDER_HOSTS.has(url.hostname.toLowerCase());
  } catch {
    return false;
  }
}
