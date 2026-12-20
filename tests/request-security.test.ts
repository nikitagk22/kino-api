import { afterEach, describe, expect, it } from "vitest";
import { isAllowedMutationOrigin } from "../lib/request-security";
import { extractClientIp } from "../lib/rate-limit";

const originalPublicUrl = process.env.PUBLIC_BASE_URL;
afterEach(() => {
  if (originalPublicUrl === undefined) delete process.env.PUBLIC_BASE_URL;
  else process.env.PUBLIC_BASE_URL = originalPublicUrl;
});

function request(origin: string | null, options: {
  url?: string;
  host?: string;
  site?: string | null;
  forwardedHost?: string;
  userAgent?: string;
  extraHeaders?: Record<string, string>;
} = {}) {
  const headers = new Headers({
    host: options.host ?? "192.168.31.218:3000",
    ...options.extraHeaders,
  });
  if (origin !== null) headers.set("origin", origin);
  if (options.site !== null) headers.set("sec-fetch-site", options.site ?? "same-origin");
  if (options.forwardedHost) headers.set("x-forwarded-host", options.forwardedHost);
  if (options.userAgent) headers.set("user-agent", options.userAgent);
  return {
    nextUrl: new URL(options.url ?? "http://kino_api:3000/api/auth/api-key"),
    headers,
  };
}

describe("mutation origin validation", () => {
  it("accepts the configured public origin when Docker sees an internal URL", () => {
    process.env.PUBLIC_BASE_URL = "http://192.168.31.218:3000";
    expect(isAllowedMutationOrigin(request("http://192.168.31.218:3000"))).toBe(true);
  });

  it("accepts the effective Host origin", () => {
    delete process.env.PUBLIC_BASE_URL;
    expect(isAllowedMutationOrigin(request("http://192.168.31.218:3000"))).toBe(true);
  });

  it("rejects a foreign and explicitly cross-site origin", () => {
    process.env.PUBLIC_BASE_URL = "http://192.168.31.218:3000";
    expect(isAllowedMutationOrigin(request("https://evil.example", { site: "cross-site" }))).toBe(false);
    expect(isAllowedMutationOrigin(request("https://evil.example", { site: "same-site" }))).toBe(false);
    expect(isAllowedMutationOrigin(request("http://192.168.31.218:3000", { site: "cross-site" }))).toBe(false);
  });

  it("does not trust Host or X-Forwarded-Host when PUBLIC_BASE_URL is configured", () => {
    process.env.PUBLIC_BASE_URL = "https://api.example.com";
    const spoofed = request("https://evil.example", {
      url: "http://kino_api:3000/api/auth/api-key",
      host: "evil.example",
      forwardedHost: "evil.example",
    });
    expect(isAllowedMutationOrigin(spoofed)).toBe(false);
  });

  it("requires Origin or same-origin Fetch Metadata for browser mutations", () => {
    process.env.PUBLIC_BASE_URL = "https://api.example.com";
    expect(isAllowedMutationOrigin(request(null, { site: "same-origin" }))).toBe(true);
    expect(isAllowedMutationOrigin(request(null, { site: "cross-site" }))).toBe(false);
    expect(isAllowedMutationOrigin(request(null, { site: "same-site" }))).toBe(false);
    expect(isAllowedMutationOrigin(request(null, { site: null, userAgent: "Mozilla/5.0 (X11; Linux x86_64)" }))).toBe(false);
    expect(isAllowedMutationOrigin(request(null, {
      site: null,
      extraHeaders: { "sec-fetch-mode": "cors", "sec-fetch-dest": "empty" },
    }))).toBe(false);
  });

  it("keeps CLI and API clients without Origin working", () => {
    process.env.PUBLIC_BASE_URL = "https://api.example.com";
    expect(isAllowedMutationOrigin(request(null, { site: null, userAgent: "curl/8.7.1" }))).toBe(true);
    expect(isAllowedMutationOrigin(request(null, { site: null }))).toBe(true);
  });
});

describe("extractClientIp behind reverse proxies", () => {
  it("prioritizes x-real-ip", () => {
    const headers = new Headers({
      "x-real-ip": "203.0.113.195",
      "x-forwarded-for": "10.0.0.2, 10.0.0.3",
    });
    expect(extractClientIp(headers)).toBe("203.0.113.195");
  });

  it("falls back to x-forwarded-for", () => {
    const headers = new Headers({ "x-forwarded-for": "198.51.100.7, 10.0.0.1" });
    expect(extractClientIp(headers)).toBe("198.51.100.7");
  });

  it("supports IPv6 addresses", () => {
    const headers = new Headers({ "x-real-ip": "2a06:98c0:3600::103" });
    expect(extractClientIp(headers)).toBe("2a06:98c0:3600::103");
  });

  it("falls back to 127.0.0.1 when no valid IP header is found", () => {
    const headers = new Headers({ "x-real-ip": "invalid-ip-string" });
    expect(extractClientIp(headers)).toBe("127.0.0.1");
  });
});

describe("isMasterApiKey authorization", () => {
  const originalApiKeys = process.env.API_KEYS;
  const originalDisable = process.env.DISABLE_API_AUTH;

  afterEach(() => {
    if (originalApiKeys === undefined) delete process.env.API_KEYS;
    else process.env.API_KEYS = originalApiKeys;
    if (originalDisable === undefined) delete process.env.DISABLE_API_AUTH;
    else process.env.DISABLE_API_AUTH = originalDisable;
  });

  it("identifies configured master API keys from Bearer and X-API-Key", async () => {
    const { isMasterApiKey } = await import("../lib/http");
    process.env.API_KEYS = "master-secret-1, master-secret-2";

    const reqWithBearer = {
      headers: new Headers({ authorization: "Bearer master-secret-1" }),
    } as any;
    expect(isMasterApiKey(reqWithBearer)).toBe(true);

    const reqWithHeader = {
      headers: new Headers({ "x-api-key": "master-secret-2" }),
    } as any;
    expect(isMasterApiKey(reqWithHeader)).toBe(true);

    const reqWithInvalid = {
      headers: new Headers({ "x-api-key": "wrong-secret" }),
    } as any;
    expect(isMasterApiKey(reqWithInvalid)).toBe(false);

    const reqWithoutAuth = {
      headers: new Headers(),
    } as any;
    expect(isMasterApiKey(reqWithoutAuth)).toBe(false);
  });

  it("rejects the example placeholder as a master key", async () => {
    const { isMasterApiKey } = await import("../lib/http");
    process.env.API_KEYS = "replace-with-a-long-random-key";
    const req = {
      headers: new Headers({ "x-api-key": "replace-with-a-long-random-key" }),
    } as any;
    expect(isMasterApiKey(req)).toBe(false);
  });
});
