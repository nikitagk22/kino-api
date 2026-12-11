import { describe, expect, it } from "vitest";
import { isPlaceholderSecret } from "../lib/secret-validation";

describe("secret validation", () => {
  it("rejects empty, example and change-me values", () => {
    expect(isPlaceholderSecret("")).toBe(true);
    expect(isPlaceholderSecret(undefined)).toBe(true);
    expect(isPlaceholderSecret("replace-with-a-long-random-key")).toBe(true);
    expect(isPlaceholderSecret("replace-with-catalog-sync-key")).toBe(true);
    expect(isPlaceholderSecret("change-me")).toBe(true);
  });

  it("accepts a real generated value", () => {
    expect(isPlaceholderSecret("kino_live_7f4b2a9c8d1e")).toBe(false);
  });
});
