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
  /** Overall time budget for all attempts and Retry-After/backoff sleeps. */
  deadlineMs?: number;
  maxAttempts?: number;
  backoffMs?: number;
  maxBackoffMs?: number;
  maxBytes?: number;
  signal?: AbortSignal;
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

export interface ProviderHttpFailure {
  kind: "rate_limited" | "payment_required" | "unauthorized" | "forbidden";
  cooldownSec: number;
}

/** Classify provider HTTP quota/auth failures and honour Retry-After. */
export function providerHttpFailure(
  status: number,
  headers: Pick<Headers, "get">,
  fallbackCooldownSec = 60,
): ProviderHttpFailure | null {
  const kind = status === 429
    ? "rate_limited"
    : status === 402
      ? "payment_required"
      : status === 401
        ? "unauthorized"
        : status === 403
          ? "forbidden"
          : null;
  if (!kind) return null;
  const retryAfterMs = parseRetryAfterMs(headers.get("retry-after"));
  const fallbackSec = Math.max(1, Math.floor(fallbackCooldownSec));
  const cooldownSec = retryAfterMs === null
    ? fallbackSec
    : Math.max(1, Math.ceil(retryAfterMs / 1000));
  return { kind, cooldownSec };
}

function abortSignal(ms: number): AbortSignal {
  return AbortSignal.timeout(Math.max(1, Math.round(ms)));
}

function sleep(ms: number, signal?: AbortSignal): Promise<boolean> {
  if (signal?.aborted) return Promise.resolve(false);
  if (ms <= 0) return Promise.resolve(true);
  return new Promise((resolve) => {
    let settled = false;
    const finish = (completed: boolean) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
      resolve(completed);
    };
    const onAbort = () => finish(false);
    const timer = setTimeout(() => finish(true), ms);
    timer.unref?.();
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

function combineAbortSignals(timeoutMs: number, external?: AbortSignal): { signal: AbortSignal; cleanup: () => void } {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), Math.max(1, Math.round(timeoutMs)));
  timer.unref?.();
  const onAbort = () => controller.abort();
  if (external?.aborted) controller.abort();
  else external?.addEventListener("abort", onAbort, { once: true });
  return {
    signal: controller.signal,
    cleanup: () => {
      clearTimeout(timer);
      external?.removeEventListener("abort", onAbort);
    },
  };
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
    signal: externalSignal,
    fetchImpl = fetch,
  } = options;
  const attempts = Math.max(1, Math.floor(maxAttempts));
  const startedAt = Date.now();
  const deadlineMs = Math.max(1, options.deadlineMs ?? Math.max(timeoutMs, 15_000));
  const deadlineAt = startedAt + deadlineMs;
  let lastError: unknown = null;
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

  if (externalSignal?.aborted) {
    observe(0);
    throw new ProviderRequestError(provider, `${provider} request aborted`, 0);
  }

  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    const remainingBeforeAttempt = deadlineAt - Date.now();
    if (remainingBeforeAttempt <= 0) {
      lastError = new Error(`deadline of ${deadlineMs}ms exceeded`);
      break;
    }
    const { signal: attemptSignal, cleanup } = combineAbortSignals(
      Math.min(timeoutMs, remainingBeforeAttempt),
      externalSignal,
    );
    try {
      const response = await fetchImpl(url, {
        method,
        headers,
        signal: attemptSignal,
        cache: "no-store",
      });
      const declared = Number(response.headers.get("content-length") ?? 0);
      if (Number.isFinite(declared) && declared > maxBytes) {
        throw new ProviderRequestError(provider, `response exceeds ${maxBytes} bytes`, response.status);
      }
      const body = await readLimitedText(response, maxBytes, provider);
      if (isRetryableStatus(response.status)) {
        const retryAfter = parseRetryAfterMs(response.headers.get("retry-after"));
        const remaining = deadlineAt - Date.now();
        const jitter = 0.75 + Math.random() * 0.5;
        const backoff = Math.min(maxBackoffMs, backoffMs * 2 ** (attempt - 1) * jitter);
        // A provider Retry-After is authoritative and must not be truncated to
        // maxBackoffMs; if it does not fit the remaining request budget, return
        // the response immediately so callers can surface the hint.
        const delay = retryAfter ?? backoff;
        if (attempt < attempts && delay < remaining) {
          const slept = await sleep(delay, externalSignal);
          if (!slept) {
            lastError = new Error("request aborted while waiting to retry");
            break;
          }
          continue;
        }
        observe(response.status);
        return { status: response.status, ok: false, headers: response.headers, body };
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
      const remaining = deadlineAt - Date.now();
      if (remaining <= 0 || externalSignal?.aborted) break;
      const jitter = 0.75 + Math.random() * 0.5;
      const delay = Math.min(maxBackoffMs, backoffMs * 2 ** (attempt - 1) * jitter, remaining);
      const slept = await sleep(delay, externalSignal);
      if (!slept) {
        lastError = new Error("request aborted while waiting to retry");
        break;
      }
    } finally {
      cleanup();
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
    const retryAfterMs = parseRetryAfterMs(response.headers.get("retry-after"));
    throw new ProviderRequestError(
      options.provider,
      `${options.provider} HTTP ${response.status}`,
      response.status,
      retryAfterMs,
    );
  }
  try {
    return { data: JSON.parse(response.body) as T, response };
  } catch {
    throw new ProviderRequestError(options.provider, `${options.provider} returned invalid JSON`, response.status);
  }
}
