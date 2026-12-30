import { describe, expect, it } from "vitest";
import { DEFAULT_API_KEY_PREFIX, generateApiKey, hashApiKey, parseCliArgs } from "../scripts/api-key.mjs";

describe("API key CLI", () => {
  it("generates KinoAPI-prefixed keys with high entropy", () => {
    const key = generateApiKey();
    expect(key).toMatch(/^KinoAPI[A-Za-z0-9_-]{43}$/);
    expect(generateApiKey()).not.toBe(key);
    expect(hashApiKey(key)).toMatch(/^[0-9a-f]{64}$/);
    expect(DEFAULT_API_KEY_PREFIX).toBe("KinoAPI");
  });

  it("supports a custom prefix and validates it", () => {
    expect(generateApiKey({ prefix: "MyKey_" })).toMatch(/^MyKey_[A-Za-z0-9_-]{43}$/);
    expect(() => generateApiKey({ prefix: "bad prefix" })).toThrow(/prefix/);
  });

  it("parses CLI options with separate values and --key=value", () => {
    expect(parseCliArgs(["create", "--name", "My key", "--limit=5", "--json"])).toEqual({
      command: "create",
      options: { name: "My key", limit: "5", json: true },
    });
    expect(parseCliArgs(["generate"])).toEqual({ command: "generate", options: {} });
    expect(() => parseCliArgs(["create", "--unknown", "x"])).toThrow(/Unknown option/);
  });
});
