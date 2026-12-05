import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { EventDetail } from "@/components/event-detail";
import type { AppEventDetail } from "@/lib/types";

import { eventDetail, job } from "./factories";
import { apiError, mockFetch, renderWithSWR } from "./helpers";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

afterEach(() => {
  vi.unstubAllGlobals();
  push.mockReset();
});

function serve(detail: AppEventDetail) {
  return mockFetch((path, init) =>
    init?.method === "POST" ? job({ id: 9 }) : path === `/api/events/${detail.id}` ? detail : [],
  );
}

describe("EventDetail start button", () => {
  it("offers a manual start for a CI event triaged for the agent", async () => {
    const fetchMock = serve(eventDetail({ payload: { triage: { outcome: "agent" } } }));
    renderWithSWR(<EventDetail eventId={1} />);

    fireEvent.click(await screen.findByRole("button", { name: "Avvia sessione ora" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/jobs/9"));
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === "POST");
    expect(JSON.parse(String(post?.[1]?.body))).toEqual({ event_id: 1 });
  });

  it("shows the guardrail reason and offers to unblock", async () => {
    serve(
      eventDetail({
        payload: { triage: { outcome: "agent" }, guard: { reason: "2 correzioni consecutive" } },
      }),
    );
    renderWithSWR(<EventDetail eventId={1} />);

    expect(await screen.findByRole("button", { name: "Sblocca e avvia" })).toBeTruthy();
    expect(screen.getByText("2 correzioni consecutive")).toBeTruthy();
  });

  it("offers nothing for review threads from untrusted authors only", async () => {
    serve(eventDetail({ kind: "review_threads", mr_id: 1, payload: { trusted: 0 } }));
    renderWithSWR(<EventDetail eventId={1} />);

    await screen.findByText(/"trusted": 0/);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("links the job already working on the event", async () => {
    serve(eventDetail({ status: "merged_into_job", job_id: 5 }));
    renderWithSWR(<EventDetail eventId={1} />);

    const link = await screen.findByRole("link", { name: "Sessione agente #5" });
    expect(link.getAttribute("href")).toBe("/jobs/5");
  });
});

describe("EventDetail CI retry", () => {
  it("retries the failed CI jobs of an open event", async () => {
    const detail = eventDetail({ payload: { triage: { outcome: "retry_suggested" } }, can_retry_ci: true });
    const fetchMock = mockFetch((_path, init) =>
      init?.method === "POST" ? { ...detail, status: "obsolete", can_retry_ci: false } : detail,
    );
    renderWithSWR(<EventDetail eventId={1} />);

    fireEvent.click(await screen.findByRole("button", { name: "Rilancia job CI" }));
    await waitFor(() => {
      const post = fetchMock.mock.calls.find(([, init]) => init?.method === "POST");
      expect(String(post?.[0])).toMatch(/\/api\/events\/1\/retry-ci$/);
    });
  });

  it("shows why GitLab refused the retry", async () => {
    const detail = eventDetail({ can_retry_ci: true });
    mockFetch((_path, init) => (init?.method === "POST" ? apiError(400, "Nessun job CI rilanciato") : detail));
    renderWithSWR(<EventDetail eventId={1} />);

    fireEvent.click(await screen.findByRole("button", { name: "Rilancia job CI" }));
    expect(await screen.findByText("Nessun job CI rilanciato")).toBeTruthy();
  });
});
