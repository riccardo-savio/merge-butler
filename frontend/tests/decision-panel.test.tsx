import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { DecisionPanel, proposalChecks } from "@/components/decision-panel";
import type { JobDetail } from "@/lib/types";

import { job } from "./factories";

function detail(overrides: Partial<JobDetail> = {}): JobDetail {
  return {
    ...job(),
    event_ids: [],
    result: null,
    inspection: null,
    hook_decisions: 0,
    hook_blocks: [],
    test_output: null,
    effective_autonomy: "propose",
    can_allow_approval: false,
    can_retry_ci: false,
    threads: [],
    ...overrides,
  };
}

const INSPECTION = {
  head: "a",
  commits: [{ sha: "a1", subject: "fix", co_author: "Claude", is_merge: false }],
  diff_lines: 6,
  files_changed: 1,
  paths: [],
  dirty: [],
  warnings: ["file fuori dai path previsti"],
};

describe("DecisionPanel", () => {
  it("lists what the orchestrator verified on a proposal", () => {
    expect(proposalChecks(detail({ test_output: "ok", inspection: INSPECTION }))).toEqual([
      { ok: true, text: "Test dell'orchestratore verdi" },
      { ok: true, text: "1 commit con Co-Authored-By" },
      { ok: true, text: "6 righe in 1 file" },
      { ok: false, text: "file fuori dai path previsti" },
    ]);
  });

  it("asks to approve or discard a proposal", () => {
    const onAction = vi.fn();
    render(
      <DecisionPanel job={detail({ status: "waiting_approval" })} busy={false} error={null} onAction={onAction} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Approva e push" }));
    fireEvent.click(screen.getByRole("button", { name: "Scarta la proposta" }));
    expect(onAction.mock.calls).toEqual([["approve"], ["discard"]]);
  });

  it("explains a stopped session and offers the diff-guard override", () => {
    const onAction = vi.fn();
    render(
      <DecisionPanel
        job={detail({ status: "needs_human", needs_human_reason: "diff troppo grande", can_allow_approval: true })}
        busy={false}
        error="409: già approvato"
        onAction={onAction}
      />,
    );
    expect(screen.getByText("diff troppo grande")).toBeTruthy();
    expect(screen.getByText("409: già approvato")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Consenti approvazione" }));
    expect(onAction).toHaveBeenCalledWith("allow-approval");
  });

  it("offers to retry the CI jobs of a stopped session", () => {
    const onAction = vi.fn();
    render(
      <DecisionPanel
        job={detail({ status: "needs_human", needs_human_reason: "push rifiutato", can_retry_ci: true })}
        busy={false}
        error={null}
        onAction={onAction}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Rilancia job CI" }));
    expect(onAction).toHaveBeenCalledWith("retry-ci");
  });

  it("lets a stopped session solved elsewhere be marked as resolved", () => {
    const onAction = vi.fn();
    render(
      <DecisionPanel
        job={detail({ status: "needs_human", needs_human_reason: "conflitti con main" })}
        busy={false}
        error={null}
        onAction={onAction}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Segna come risolta" }));
    expect(onAction).toHaveBeenCalledWith("resolve");
  });

  it("does not offer to resolve a session with draft replies", () => {
    const draft = { id: 1, status: "draft" } as JobDetail["threads"][number];
    render(
      <DecisionPanel
        job={detail({ status: "needs_human", threads: [draft] })}
        busy={false}
        error={null}
        onAction={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: "Segna come risolta" })).toBeNull();
  });

  it("offers no CI retry when nothing is left to retry", () => {
    render(<DecisionPanel job={detail({ status: "failed" })} busy={false} error={null} onAction={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Rilancia job CI" })).toBeNull();
  });

  it("lets a running session be cancelled", () => {
    const onAction = vi.fn();
    render(<DecisionPanel job={detail({ status: "running" })} busy={false} error={null} onAction={onAction} />);
    fireEvent.click(screen.getByRole("button", { name: "Annulla la sessione" }));
    expect(onAction).toHaveBeenCalledWith("cancel");
  });
});
