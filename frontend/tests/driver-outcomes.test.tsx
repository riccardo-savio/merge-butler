import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DriverOutcomes } from "@/components/driver-outcomes";

import { job } from "./factories";
import { calledPaths, mockFetch, renderWithSWR } from "./helpers";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("DriverOutcomes", () => {
  it("counts the outcomes and filters the jobs by driver", async () => {
    const fetchMock = mockFetch((path) =>
      path.includes("driver=pi")
        ? [job({ id: 2, driver: "pi", status: "needs_human" })]
        : [job({ id: 1, status: "failed" }), job({ id: 2, driver: "pi", status: "needs_human" })],
    );
    renderWithSWR(<DriverOutcomes />);
    await waitFor(() => expect(screen.getByText("Falliti").nextElementSibling?.textContent).toBe("1"));
    expect(screen.getByText("ultimi 2 job")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "pi" }));
    await waitFor(() => expect(calledPaths(fetchMock)).toContain("/api/jobs?limit=200&driver=pi"));
    await waitFor(() => expect(screen.getByText("Falliti").nextElementSibling?.textContent).toBe("0"));
    expect(screen.getByText("Serve un umano").nextElementSibling?.textContent).toBe("1");
  });
});
