/**
 * Resilient HTTP helper for server-side provider calls.
 *
 * It centralises the policy used by lazy/enrichment endpoints:
 * timeout, bounded response size, retries for transport/429/5xx only,
 * Retry-After parsing and backoff jitter.  Deterministic 4xx responses are
 * returned immediately so callers can classify 404/401 without extra delay.
 * URLs are never embedded in thrown errors because they may contain API keys.
 */

import { recordApiMetric } from "./metrics";

export interface ProviderRequestOptions {
  provider: string;
  method?: string;
  headers?: Record<string, string>;
  timeoutMs?: number;
  maxAttempts?: number;
  backoffMs?: number;
  maxBackoffMs?: number;
  maxBytes?: number;
  fetchImpl?: typeof fetch;
}

export interface ProviderResponse {
  status: number;
  ok: boolean;
  headers: Headers;
  body: string;
}

export class ProviderRequestError extends Error {
  constructor(
    public readonly provider: string,
    message: string,
    public readonly status = 0,
    public readonly retryAfterMs: number | null = null,
  ) {
    super(message);
    this.name = "ProviderRequestError";
  }
}

const DEFAULT_MAX_BYTES = 5 * 1024 * 1024;

function isRetryableStatus(status: number): boolean {
  return status === 429 || (status >= 500 && status <= 599);
}

/**
 * Redact credentials from URLs and free-form error/log text. Query values are
 * masked wholesale, userinfo is stripped and common key/token assignments are
 * masked even when they are not part of a URL.
 */
export function sanitizeSensitiveText(value: string): string {
  return value
    .replace(/https?:\/\/[^\s"'<>]+/gi, (url) => url
      .replace(/\/\/[^/@\s]+@/, "//***@")
      .replace(/([?&][^=\s&#]+)=([^&\s#]*)/g, "$1=***")
      .replace(/#.*$/, ""))
    .replace(/([?&][^=\s&]+)=([^&\s]*)/g, "$1=***")
    .replace(/\b(api[_-]?key|apikey|token|secret|password|authorization|x-api-key)\b(\s*[:=]\s*)([^\s,;&]+)/gi, "$1$2***");
}

export function sanitizeErrorText(cause: unknown): string {
  if (cause instanceof Error) return sanitizeSensitiveText(cause.message);
  return sanitizeSensitiveText(String(cause));
}

export function parseRetryAfterMs(value: string | null | undefined, now = Date.now()): number | null {
  if (!value) return null;
  const raw = value.trim();
  if (!raw) return null;
  const seconds = Number(raw);
  if (Number.isFinite(seconds)) return seconds >= 0 ? Math.round(seconds * 1000) : null;
  const timestamp = Date.parse(raw);
  if (!Number.isFinite(timestamp)) return null;
  return Math.max(0, timestamp - now);
}

function abortSignal(ms: number): AbortSignal {
  return AbortSignal.timeout(Math.max(1, Math.round(ms)));
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function readLimitedText(
  response: Response,
  maxBytes: number,
  provider: string,
): Promise<string> {
  const tooLarge = () => new ProviderRequestError(
    provider,
    `response exceeds ${maxBytes} bytes`,
    response.status,
  );
  const reader = response.body?.getReader();
  if (!reader) {
    const text = await response.text();
    if (new TextEncoder().encode(text).byteLength > maxBytes) throw tooLarge();
    return text;
  }
  const decoder = new TextDecoder();
  let total = 0;
  let text = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value) continue;
      total += value.byteLength;
      if (total > maxBytes) {
        await reader.cancel().catch(() => {});
        throw tooLarge();
      }
      text += decoder.decode(value, { stream: true });
    }
    text += decoder.decode();
    return text;
  } finally {
    reader.releaseLock();
  }
}

export async function providerRequest(url: string, options: ProviderRequestOptions): Promise<ProviderResponse> {
  const {
    provider,
    method = "GET",
    headers = {},
    timeoutMs = 8000,
    maxAttempts = 3,
    backoffMs = 500,
    maxBackoffMs = 5000,
    maxBytes = DEFAULT_MAX_BYTES,
    fetchImpl = fetch,
  } = options;
  const attempts = Math.max(1, Math.floor(maxAttempts));
  let lastError: unknown = null;
  const startedAt = Date.now();
  const observe = (status: number) => {
    try {
      recordApiMetric({
        keyPrefix: "provider",
        endpoint: `provider:${provider}`,
        status,
        durationMs: Date.now() - startedAt,
      });
    } catch {
      // Metrics must never change provider behavior.
    }
  };

  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    try {
      const response = await fetchImpl(url, {
        method,
        headers,
        signal: abortSignal(timeoutMs),
        cache: "no-store",
      });
      const declared = Number(response.headers.get("content-length") ?? 0);
      if (Number.isFinite(declared) && declared > maxBytes) {
        throw new ProviderRequestError(provider, `response exceeds ${maxBytes} bytes`, response.status);
      }
      const body = await readLimitedText(response, maxBytes, provider);
      if (isRetryableStatus(response.status) && attempt < attempts) {
        const retryAfter = parseRetryAfterMs(response.headers.get("retry-after"));
        const jitter = 0.75 + Math.random() * 0.5;
        const delay = Math.min(
          maxBackoffMs,
          retryAfter ?? backoffMs * 2 ** (attempt - 1) * jitter,
        );
        await sleep(delay);
        continue;
      }
      if (response.status >= 200 && response.status < 300) {
        observe(response.status);
        return { status: response.status, ok: true, headers: response.headers, body };
      }
      observe(response.status);
      return { status: response.status, ok: false, headers: response.headers, body };
    } catch (cause) {
      if (cause instanceof ProviderRequestError && cause.message.startsWith("response exceeds")) {
        observe(cause.status);
        throw cause;
      }
      lastError = cause;
      if (attempt >= attempts) break;
      const jitter = 0.75 + Math.random() * 0.5;
      await sleep(Math.min(maxBackoffMs, backoffMs * 2 ** (attempt - 1) * jitter));
    }
  }

  observe(0);
  const detail = sanitizeErrorText(lastError);
  throw new ProviderRequestError(provider, `${provider} request failed after ${attempts} attempts: ${detail}`);
}

export async function providerRequestJson<T = Record<string, unknown>>(
  url: string,
  options: ProviderRequestOptions,
): Promise<{ data: T; response: ProviderResponse }> {
  const response = await providerRequest(url, {
    ...options,
    headers: { Accept: "application/json", ...(options.headers ?? {}) },
  });
  if (!response.ok) {
    throw new ProviderRequestError(options.provider, `${options.provider} HTTP ${response.status}`, response.status);
  }
  try {
    return { data: JSON.parse(response.body) as T, response };
  } catch {
    throw new ProviderRequestError(options.provider, `${options.provider} returned invalid JSON`, response.status);
  }
}
