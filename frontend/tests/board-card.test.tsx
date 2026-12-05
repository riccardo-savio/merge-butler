import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { BoardCardView } from "@/components/board";
import { buildBoard, type BoardCard } from "@/lib/board";

import { event, eventDetail, job, mr } from "./factories";
import { calledPaths, mockFetch, renderWithSWR } from "./helpers";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

afterEach(() => {
  vi.unstubAllGlobals();
  push.mockReset();
});

function onlyCard(...args: Parameters<typeof buildBoard>): BoardCard {
  const cards = Object.values(buildBoard(...args).columns).flat();
  expect(cards).toHaveLength(1);
  return cards[0]!;
}

describe("BoardCardView", () => {
  it("unblocks a held event from the card and shows its failures on demand", async () => {
    const held = event({
      id: 3,
      mr_id: 1,
      mr_iid: 76,
      payload: { triage: { outcome: "agent" }, guard: { reason: "limite giornaliero" } },
    });
    const fetchMock = mockFetch((path, init) => {
      if (init?.method === "POST") return job({ id: 9 });
      return path === "/api/events/3" ? eventDetail({ ...held }) : [];
    });
    const card = onlyCard([mr({ id: 1, iid: 76, head_pipeline_status: "failed", ci_triage_outcome: "agent" })], [], [held]);
    renderWithSWR(<BoardCardView card={card} />);

    expect(screen.getByText("Fermato dal guardrail: limite giornaliero.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Vedi i job falliti" }));
    await waitFor(() => expect(calledPaths(fetchMock)).toContain("/api/events/3"));

    fireEvent.click(screen.getByRole("button", { name: "Sblocca e avvia" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/jobs/9"));
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === "POST");
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({ event_id: 3 });
  });

  it("links a proposal to its review page", () => {
    mockFetch(() => []);
    const card = onlyCard([mr({ id: 1 })], [job({ id: 12, mr_id: 1, status: "waiting_approval", diff_lines: 6, files_changed: 1 })], []);
    renderWithSWR(<BoardCardView card={card} />);

    expect(screen.getByRole("link", { name: "Rivedi e approva" }).getAttribute("href")).toBe("/jobs/12");
    expect(screen.getByText("6 righe in 1 file")).toBeTruthy();
  });

  it("shows the last tool call of a running session and can stop it", async () => {
    const fetchMock = mockFetch((path, init) => {
      if (init?.method === "POST") return job({ id: 14, status: "cancelled" });
      if (path === "/api/jobs/14/events?tail=30") {
        return [
          {
            id: 1,
            ts: "2026-10-30T10:00:00Z",
            type: "assistant",
            payload: { message: { content: [{ type: "tool_use", name: "Bash", input: { command: "pytest -q" } }] } },
          },
        ];
      }
      return [];
    });
    const card = onlyCard([mr({ id: 1 })], [job({ id: 14, mr_id: 1, status: "running", started_at: "2026-10-30T10:00:00Z" })], []);
    renderWithSWR(<BoardCardView card={card} />);

    expect(await screen.findByText("pytest -q")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Ferma" }));
    await waitFor(() => expect(calledPaths(fetchMock)).toContain("/api/jobs/14/cancel"));
  });

  it("marks a stopped session as resolved from the card", async () => {
    const fetchMock = mockFetch((_path, init) => (init?.method === "POST" ? job({ id: 33, status: "done" }) : []));
    const stopped = job({ id: 33, mr_id: null, ref: "quality", status: "needs_human", needs_human_reason: "retry rifiutato" });
    const card = onlyCard([], [stopped], []);
    renderWithSWR(<BoardCardView card={card} />);

    expect(screen.getByText("retry rifiutato")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Segna risolta" }));
    await waitFor(() => expect(calledPaths(fetchMock)).toContain("/api/jobs/33/resolve"));
  });

  it("badges a card whose job ran with Pi, not one with claude", () => {
    mockFetch(() => []);
    const piCard = onlyCard([mr({ id: 1 })], [job({ id: 12, mr_id: 1, status: "waiting_approval", driver: "pi" })], []);
    const { unmount } = renderWithSWR(<BoardCardView card={piCard} />);
    expect(screen.getByText("pi")).toBeTruthy();
    unmount();

    const claudeCard = onlyCard([mr({ id: 1 })], [job({ id: 13, mr_id: 1, status: "waiting_approval", driver: "claude" })], []);
    renderWithSWR(<BoardCardView card={claudeCard} />);
    expect(screen.queryByText("pi")).toBeNull();
  });

  it("points a repo without clone to its settings", () => {
    mockFetch(() => []);
    const card = onlyCard([mr({ id: 1, head_pipeline_status: "success", repo_status: "unmapped" })], [], []);
    renderWithSWR(<BoardCardView card={card} />);

    expect(screen.getByRole("link", { name: "Configura" }).getAttribute("href")).toBe("/repos");
    expect(screen.queryByRole("button")).toBeNull();
  });
});
