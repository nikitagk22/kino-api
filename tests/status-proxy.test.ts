import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import { proxy } from "../proxy";

const originalFetch = global.fetch;

beforeEach(() => {
  global.fetch = vi.fn();
});

afterEach(() => {
  global.fetch = originalFetch;
  vi.restoreAllMocks();
});

function statusRequest() {
  return new NextRequest("https://kinoapi.example/status");
}

describe("status proxy", () => {
  it("returns the status page when the health endpoint is healthy", async () => {
    vi.mocked(global.fetch).mockResolvedValue(new Response('{"status":"ok"}', { status: 200 }));
    const response = await proxy(statusRequest());
    expect(response.status).toBe(200);
    expect(response.headers.get("x-middleware-next")).toBe("1");
    expect(global.fetch).toHaveBeenCalledWith(
      expect.stringMatching(/\/health$/),
      expect.objectContaining({ cache: "no-store" }),
    );
  });

  it("returns 503 when the database health check fails", async () => {
    vi.mocked(global.fetch).mockResolvedValue(new Response('{"status":"unavailable"}', { status: 503 }));
    const response = await proxy(statusRequest());
    expect(response.status).toBe(503);
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(await response.text()).toContain("Наблюдаем неполадки");
  });

  it("returns 503 when the health endpoint is unreachable", async () => {
    vi.mocked(global.fetch).mockRejectedValue(new Error("connect ECONNREFUSED"));
    const response = await proxy(statusRequest());
    expect(response.status).toBe(503);
  });

  it("does not intercept other routes", async () => {
    const request = new NextRequest("https://kinoapi.example/docs");
    const response = await proxy(request);
    expect(response.headers.get("x-middleware-next")).toBe("1");
    expect(global.fetch).not.toHaveBeenCalled();
  });
});
