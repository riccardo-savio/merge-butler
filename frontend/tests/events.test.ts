import { describe, expect, it } from "vitest";

import { eventTarget, guardReason, triageOutcome } from "@/lib/events";

import { event } from "./factories";

describe("eventTarget", () => {
  it("names MR events by iid and branch events by ref", () => {
    expect(eventTarget(event({ mr_iid: 76 }))).toBe("search-api!76");
    expect(eventTarget(event({ kind: "branch_ci_failed", ref: "feat/x" }))).toBe(
      "search-api@feat/x",
    );
  });
});

describe("triageOutcome", () => {
  it("reads the outcome from the payload and ignores anything else", () => {
    expect(triageOutcome(event({ payload: { triage: { outcome: "retrying" } } }))).toBe("retrying");
    expect(triageOutcome(event({ payload: {} }))).toBeNull();
    expect(triageOutcome(event({ payload: { triage: { outcome: "bogus" } } }))).toBeNull();
    expect(triageOutcome(event({ payload: { triage: "x" } }))).toBeNull();
  });
});

describe("guardReason", () => {
  it("reads the guardrail reason from the payload", () => {
    expect(guardReason(event({ payload: {} }))).toBeNull();
    expect(guardReason(event({ payload: { guard: "x" } }))).toBeNull();
    expect(guardReason(event({ payload: { guard: { reason: "2 correzioni" } } }))).toBe("2 correzioni");
  });
});
