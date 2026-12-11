import { describe, expect, it } from "vitest";
import { ipRateLimitPerSecond, ipRateLimitBurst, normalizeClientIp, extractClientIp } from "../lib/rate-limit";
import {
  normalizeIpInput,
  parseBanMinutes,
  parseBanReason,
  parseIpStatsSort,
} from "../lib/ip-admin";

describe("per-IP client identity", () => {
  it("uses the documented 8 rps base and 2-request burst", () => {
    expect(ipRateLimitPerSecond()).toBe(8);
    expect(ipRateLimitBurst()).toBe(2);
  });

  it("normalizes IPv4-mapped IPv6 addresses", () => {
    expect(normalizeClientIp("::ffff:203.0.113.7")).toBe("203.0.113.7");
    expect(normalizeClientIp("[::ffff:198.51.100.9]")).toBe("198.51.100.9");
  });

  it("strips IPv6 zone identifiers", () => {
    expect(normalizeClientIp("2a06:98c0:3600::103%eth0")).toBe("2a06:98c0:3600::103");
  });

  it("keeps regular IPv4 and canonicalizes IPv6 values", () => {
    expect(normalizeClientIp("203.0.113.7")).toBe("203.0.113.7");
    expect(normalizeClientIp("2a06:98c0:3600::103")).toBe("2a06:98c0:3600::103");
    expect(normalizeClientIp("2A06:98C0:3600:0:0:0:0:103")).toBe("2a06:98c0:3600::103");
  });

  it("uses the normalized client IP from proxy headers", () => {
    const headers = new Headers({ "x-real-ip": "::ffff:203.0.113.7" });
    expect(extractClientIp(headers)).toBe("203.0.113.7");
  });
});

describe("IP admin validation", () => {
  it("accepts IPv4 and IPv6 values", () => {
    expect(normalizeIpInput("203.0.113.10")).toBe("203.0.113.10");
    expect(normalizeIpInput("[2a06:98c0:3600::103]")).toBe("2a06:98c0:3600::103");
    expect(normalizeIpInput("[2A06:98C0:3600:0:0:0:0:103]")).toBe("2a06:98c0:3600::103");
    expect(normalizeIpInput("not-an-ip")).toBeNull();
  });

  it("limits ban duration to 1 minute..30 days", () => {
    expect(parseBanMinutes(1)).toBe(1);
    expect(parseBanMinutes("60")).toBe(60);
    expect(parseBanMinutes(43_200)).toBe(43_200);
    expect(parseBanMinutes(0)).toBeNull();
    expect(parseBanMinutes(43_201)).toBeNull();
    expect(parseBanMinutes(1.5)).toBeNull();
    expect(parseBanMinutes("abc")).toBeNull();
  });

  it("normalizes reasons and sort values", () => {
    expect(parseBanReason("  parser  ")).toBe("parser");
    expect(parseBanReason("   ")).toBeNull();
    expect(parseBanReason(123)).toBeNull();
    expect(parseIpStatsSort("blocked")).toBe("blocked");
    expect(parseIpStatsSort("unknown")).toBe("requests");
  });
});
