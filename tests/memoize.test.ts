import { describe, expect, it } from "vitest";
import { memoizeAsync } from "../lib/memoize";

describe("memoizeAsync", () => {
  it("deduplicates simultaneous expensive reads", async () => {
    let calls = 0;
    const loader = async () => ++calls;
    const [first, second] = await Promise.all([
      memoizeAsync("test:single-flight", 1_000, loader),
      memoizeAsync("test:single-flight", 1_000, loader),
    ]);
    expect([first, second]).toEqual([1, 1]);
    expect(calls).toBe(1);
  });
});
