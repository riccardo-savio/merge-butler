import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { JobFacts } from "@/components/job-facts";
import type { JobDetail } from "@/lib/types";

import { job } from "./factories";

function detail(overrides: Partial<JobDetail>): JobDetail {
  return { ...job(), ...overrides } as JobDetail;
}

describe("JobFacts", () => {
  it("shows driver and model, and a dash for an unknown cost", () => {
    render(<JobFacts job={detail({ driver: "pi", model: "qwen3-coder", cost_usd_estimate: null })} />);

    expect(screen.getByText("Driver").nextElementSibling?.textContent).toBe("pi");
    expect(screen.getByText("Modello").nextElementSibling?.textContent).toBe("qwen3-coder");
    expect(screen.getByText("Costo").nextElementSibling?.textContent).toBe("–");
  });

  it("shows a known cost", () => {
    render(<JobFacts job={detail({ cost_usd_estimate: 0.5 })} />);
    expect(screen.getByText("Costo").nextElementSibling?.textContent).toBe("~$0.50");
  });
});
