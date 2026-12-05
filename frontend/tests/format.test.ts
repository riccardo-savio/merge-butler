import { describe, expect, it } from "vitest";

import { duration, formatTokens, timeAgo } from "@/lib/format";

describe("timeAgo", () => {
  const now = new Date("2026-10-29T12:00:00Z");
  it("formats compact relative times", () => {
    expect(timeAgo(null, now)).toBe("mai");
    expect(timeAgo("2026-10-29T11:59:30Z", now)).toBe("30 s fa");
    expect(timeAgo("2026-10-29T11:55:00Z", now)).toBe("5 min fa");
    expect(timeAgo("2026-10-29T09:00:00Z", now)).toBe("3 h fa");
    expect(timeAgo("2026-10-27T12:00:00Z", now)).toBe("2 g fa");
  });
});

describe("duration and tokens", () => {
  it("formats durations and token counts", () => {
    expect(formatTokens(null)).toBe("–");
    expect(formatTokens(950)).toBe("950");
    expect(formatTokens(12_345)).toBe("12.3k");
    expect(formatTokens(2_500_000)).toBe("2.5M");
    expect(duration(null, null)).toBe("–");
    expect(duration("2026-10-29T10:00:00Z", "2026-10-29T10:02:05Z")).toBe("2m 5s");
    expect(duration("2026-10-29T10:00:00Z", "2026-10-29T10:00:42Z")).toBe("42s");
  });
});
