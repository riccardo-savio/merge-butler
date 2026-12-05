import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { JobStream } from "@/components/job-stream";
import type { JobStreamEvent } from "@/lib/types";

import { calledPaths, mockFetch } from "./helpers";

afterEach(() => {
  vi.unstubAllGlobals();
});

function note(id: number, message: string): JobStreamEvent {
  return { id, ts: "2026-10-30T10:00:00Z", type: "orchestrator", payload: { message } };
}

describe("JobStream", () => {
  it("fetches the new events once more when the job status changes", async () => {
    const fetchMock = mockFetch((path) => {
      if (path.endsWith("after=0")) return [note(1, "sessione avviata"), note(2, "verifica ok")];
      if (path.endsWith("after=2")) return [note(3, "approvato dalla dashboard")];
      return [];
    });
    const { rerender } = render(<JobStream jobId={4} live={false} status="waiting_approval" />);
    expect(await screen.findByText("verifica ok")).toBeTruthy();

    // Approve & push: the job leaves waiting_approval without ever being live again.
    rerender(<JobStream jobId={4} live={false} status="pushed" />);
    expect(await screen.findByText("approvato dalla dashboard")).toBeTruthy();
    expect(calledPaths(fetchMock)).toEqual([
      "/api/jobs/4/events?after=0",
      "/api/jobs/4/events?after=2",
    ]);
    expect(screen.getAllByText("sessione avviata")).toHaveLength(1);
  });

  it("does not poll a job that is not live", async () => {
    const fetchMock = mockFetch(() => []);
    render(<JobStream jobId={4} live={false} status="done" />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
