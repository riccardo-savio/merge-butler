import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { RepoList, RepoProblems } from "@/components/repo-list";

import { repo } from "./factories";
import { apiError, mockFetch } from "./helpers";

afterEach(() => {
  vi.unstubAllGlobals();
});

function lastPatch(fetchMock: ReturnType<typeof mockFetch>) {
  const call = fetchMock.mock.calls.at(-1)!;
  expect(call[1]?.method).toBe("PATCH");
  return { url: String(call[0]), body: JSON.parse(String(call[1]?.body)) };
}

function openSettings() {
  fireEvent.click(screen.getByRole("button", { name: "Altre impostazioni di app" }));
}

function localPath(): HTMLInputElement {
  return screen.getByLabelText("Percorso locale") as HTMLInputElement;
}

describe("RepoList", () => {
  it("saves the local path on blur only when it changed", async () => {
    const fetchMock = mockFetch(() => repo({ local_path: "/src/other" }));
    const onChanged = vi.fn();
    render(<RepoList repos={[repo()]} onChanged={onChanged} />);
    openSettings();

    fireEvent.blur(localPath());
    expect(fetchMock).not.toHaveBeenCalled();

    fireEvent.change(localPath(), { target: { value: "/src/other" } });
    fireEvent.blur(localPath());
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(lastPatch(fetchMock)).toEqual({
      url: expect.stringMatching(/\/api\/repos\/1$/),
      body: { local_path: "/src/other" },
    });
  });

  it("follows the server value when it changes (e.g. after a rescan)", () => {
    const { rerender } = render(<RepoList repos={[repo()]} onChanged={() => undefined} />);
    openSettings();
    rerender(<RepoList repos={[repo({ local_path: "/scan/app" })]} onChanged={() => undefined} />);
    expect(localPath().value).toBe("/scan/app");
  });

  it("reverts the draft and shows the error when the save fails", async () => {
    mockFetch(() => apiError(400, "path fuori da REPO_ROOTS"));
    render(<RepoList repos={[repo()]} onChanged={() => undefined} />);
    openSettings();

    fireEvent.change(localPath(), { target: { value: "/etc" } });
    fireEvent.blur(localPath());
    expect(await screen.findByText("path fuori da REPO_ROOTS")).toBeTruthy();
    expect(localPath().value).toBe("/src/app");
  });

  it("changes autonomy, the active switch and the denied paths", async () => {
    const fetchMock = mockFetch(() => repo());
    render(<RepoList repos={[repo({ denied_paths: ["secrets/"] })]} onChanged={() => undefined} />);

    const proponi = screen.getByRole("button", { name: "Proponi" });
    expect(proponi.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "Push" }));
    await waitFor(() => expect(lastPatch(fetchMock).body).toEqual({ autonomy_level: "push" }));

    fireEvent.click(screen.getByRole("switch", { name: "app attivo" }));
    await waitFor(() => expect(lastPatch(fetchMock).body).toEqual({ enabled: false }));

    openSettings();
    const paths = screen.getByLabelText("Path vietati");
    fireEvent.change(paths, { target: { value: "migrations/" } });
    fireEvent.keyDown(paths, { key: "Enter" });
    await waitFor(() => expect(lastPatch(fetchMock).body).toEqual({ denied_paths: ["secrets/", "migrations/"] }));
    fireEvent.click(screen.getByRole("button", { name: "Rimuovi secrets/" }));
    await waitFor(() => expect(lastPatch(fetchMock).body).toEqual({ denied_paths: [] }));
  });

  it("filters by name or path", () => {
    render(
      <RepoList
        repos={[repo(), repo({ id: 2, path_with_namespace: "team/billing-api", local_path: "/src/billing" })]}
        onChanged={() => undefined}
      />,
    );
    fireEvent.change(screen.getByRole("searchbox", { name: "Cerca un repo" }), { target: { value: "billing" } });
    expect(screen.queryByText("team/app")).toBeNull();
    expect(screen.getByText("team/billing-api")).toBeTruthy();
  });
});

describe("RepoProblems", () => {
  it("lists repos the agent cannot use, with the way to fix them", () => {
    mockFetch(() => repo());
    render(
      <RepoProblems
        repos={[
          repo(),
          repo({ id: 2, status: "unmapped", local_path: null, clone_command: "git clone x ~/projects/x" }),
          repo({ id: 3, status: "unresolved", local_path: "/src/crm" }),
          repo({ id: 4, status: "unmapped", enabled: false }),
        ]}
        onChanged={() => undefined}
      />,
    );
    expect(screen.getByText("git clone x ~/projects/x")).toBeTruthy();
    expect(screen.getByText("/src/crm")).toBeTruthy();
    expect(screen.getAllByRole("article")).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Disattiva" })).toBeTruthy();
  });
});
