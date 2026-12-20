import { afterEach, describe, expect, it, vi } from "vitest";
import { parseRetryAfterMs, providerRequest, providerRequestJson, ProviderRequestError } from "../lib/provider-http";

afterEach(() => {
  vi.restoreAllMocks();
});

function jsonResponse(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

describe("provider HTTP helper", () => {
  it("parses Retry-After seconds and HTTP dates", () => {
    expect(parseRetryAfterMs("12")).toBe(12000);
    expect(parseRetryAfterMs("0")).toBe(0);
    expect(parseRetryAfterMs("-3")).toBeNull();
    const now = Date.parse("2026-12-19T12:00:00Z");
    expect(parseRetryAfterMs("Sat, 19 Dec 2026 12:00:30 GMT", now)).toBe(30000);
    expect(parseRetryAfterMs("Sat, 19 Dec 2026 11:00:00 GMT", now)).toBe(0);
    expect(parseRetryAfterMs("nope", now)).toBeNull();
    expect(parseRetryAfterMs(null, now)).toBeNull();
  });

  it("retries 429 using Retry-After and succeeds", async () => {
    const fetchImpl = vi.fn()
      .mockResolvedValueOnce(new Response("", { status: 429, headers: { "Retry-After": "0" } }))
      .mockResolvedValueOnce(jsonResponse({ ok: true }));
    const result = await providerRequestJson("https://example.test/api", {
      provider: "tmdb",
      fetchImpl: fetchImpl as unknown as typeof fetch,
      maxAttempts: 3,
      backoffMs: 1,
    });
    expect(result.data).toEqual({ ok: true });
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("does not retry deterministic 404 responses", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(new Response("missing", { status: 404 }));
    const result = await providerRequest("https://example.test/missing", {
      provider: "tmdb",
      fetchImpl: fetchImpl as unknown as typeof fetch,
      maxAttempts: 4,
      backoffMs: 1,
    });
    expect(result.status).toBe(404);
    expect(result.ok).toBe(false);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("retries network failures and then throws a provider error", async () => {
    const fetchImpl = vi.fn().mockRejectedValue(new Error("connection reset"));
    await expect(providerRequest("https://example.test/api", {
      provider: "tmdb",
      fetchImpl: fetchImpl as unknown as typeof fetch,
      maxAttempts: 2,
      backoffMs: 1,
    })).rejects.toBeInstanceOf(ProviderRequestError);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("retries a 503 server error and returns the successful response", async () => {
    const fetchImpl = vi.fn()
      .mockResolvedValueOnce(new Response("unavailable", { status: 503 }))
      .mockResolvedValueOnce(jsonResponse({ ok: true }));
    const result = await providerRequestJson("https://example.test/api", {
      provider: "tmdb",
      fetchImpl: fetchImpl as unknown as typeof fetch,
      maxAttempts: 2,
      backoffMs: 1,
    });
    expect(result.data).toEqual({ ok: true });
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("rejects oversized responses without caching them and counts UTF-8 bytes", async () => {
    const ascii = vi.fn().mockResolvedValue(new Response("x".repeat(100), { status: 200 }));
    await expect(providerRequest("https://example.test/big", {
      provider: "tmdb",
      fetchImpl: ascii as unknown as typeof fetch,
      maxBytes: 10,
    })).rejects.toThrow("response exceeds 10 bytes");
    expect(ascii).toHaveBeenCalledTimes(1);
    const utf8 = vi.fn().mockResolvedValue(new Response("ф".repeat(10), { status: 200 }));
    await expect(providerRequest("https://example.test/big", {
      provider: "tmdb",
      fetchImpl: utf8 as unknown as typeof fetch,
      maxBytes: 10,
    })).rejects.toThrow("response exceeds 10 bytes");
  });

  it("redacts query secrets from transport error details", async () => {
    const fetchImpl = vi.fn().mockRejectedValue(new Error("failed https://example.test/?api_key=secret"));
    const promise = providerRequest("https://example.test/?api_key=secret", {
      provider: "tmdb",
      fetchImpl: fetchImpl as unknown as typeof fetch,
      maxAttempts: 1,
    });
    await expect(promise).rejects.toThrow("api_key=***");
    await expect(promise).rejects.not.toThrow("secret");
  });
});

describe("provider HTTP secret redaction", () => {
  it("redacts query values, userinfo and free-form api keys", async () => {
    const { sanitizeSensitiveText, sanitizeErrorText } = await import("../lib/provider-http");
    expect(sanitizeSensitiveText("failed https://user:pass@example.test/path?api_key=secret&x=1#frag"))
      .toBe("failed https://***@example.test/path?api_key=***&x=***");
    expect(sanitizeSensitiveText("apikey=abc123 token: xyz secret=hidden"))
      .not.toContain("abc123");
    expect(sanitizeSensitiveText("apikey=abc123 token: xyz secret=hidden"))
      .not.toContain("xyz");
    expect(sanitizeErrorText(new Error("boom https://api.test/?api_key=SECRET")))
      .not.toContain("SECRET");
  });
});

describe("provider HTTP retry hints and deadlines", () => {
  it("classifies quota and auth failures with Retry-After cooldowns", async () => {
    const { providerHttpFailure } = await import("../lib/provider-http");
    expect(providerHttpFailure(429, new Headers({ "retry-after": "120" }), 60)).toEqual({
      kind: "rate_limited", cooldownSec: 120,
    });
    expect(providerHttpFailure(402, new Headers(), 60)).toEqual({
      kind: "payment_required", cooldownSec: 60,
    });
    expect(providerHttpFailure(401, new Headers())).toEqual({ kind: "unauthorized", cooldownSec: 60 });
    expect(providerHttpFailure(403, new Headers())).toEqual({ kind: "forbidden", cooldownSec: 60 });
    expect(providerHttpFailure(500, new Headers())).toBeNull();
  });

  it("honours Retry-After longer than maxBackoffMs", async () => {
    const retryAt = "0.08";
    const fetchImpl = vi.fn()
      .mockResolvedValueOnce(new Response("", { status: 429, headers: { "Retry-After": retryAt } }))
      .mockResolvedValueOnce(jsonResponse({ ok: true }));
    const started = Date.now();
    const result = await providerRequestJson("https://example.test/retry", {
      provider: "tmdb",
      fetchImpl: fetchImpl as unknown as typeof fetch,
      maxAttempts: 2,
      backoffMs: 1,
      maxBackoffMs: 5,
      deadlineMs: 2_000,
    });
    expect(result.data).toEqual({ ok: true });
    expect(Date.now() - started).toBeGreaterThanOrEqual(50);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("stops retrying at the overall deadline", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(new Response("unavailable", { status: 503 }));
    const started = Date.now();
    const result = await providerRequest("https://example.test/slow", {
      provider: "tmdb",
      fetchImpl: fetchImpl as unknown as typeof fetch,
      maxAttempts: 5,
      backoffMs: 1_000,
      maxBackoffMs: 1_000,
      deadlineMs: 40,
    });
    expect(result.status).toBe(503);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(Date.now() - started).toBeLessThan(500);
  });

  it("returns Retry-After and status on the final JSON error", async () => {
    const fetchImpl = vi.fn().mockResolvedValue(
      new Response("limited", { status: 429, headers: { "Retry-After": "2" } }),
    );
    await expect(providerRequestJson("https://example.test/limited", {
      provider: "tmdb",
      fetchImpl: fetchImpl as unknown as typeof fetch,
      maxAttempts: 1,
      deadlineMs: 1_000,
    })).rejects.toMatchObject({ status: 429, retryAfterMs: 2_000 });
  });

  it("rejects an already aborted signal without calling fetch", async () => {
    const controller = new AbortController();
    controller.abort();
    const fetchImpl = vi.fn();
    await expect(providerRequest("https://example.test/aborted", {
      provider: "tmdb",
      fetchImpl: fetchImpl as unknown as typeof fetch,
      signal: controller.signal,
    })).rejects.toBeInstanceOf(ProviderRequestError);
    expect(fetchImpl).not.toHaveBeenCalled();
  });
});
