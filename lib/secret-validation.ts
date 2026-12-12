const PLACEHOLDER_PATTERNS = [
  /^replace-with-/i,
  /^change[-_]?me$/i,
];

export function isPlaceholderSecret(value: string | null | undefined): boolean {
  const text = (value ?? "").trim();
  if (!text) return true;
  return PLACEHOLDER_PATTERNS.some((pattern) => pattern.test(text));
}
