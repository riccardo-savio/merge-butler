import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, apiFetch } from "@/lib/api";

const fetchMock = vi.fn();
vi.stubGlobal("fetch", fetchMock);

afterEach(() => {
  fetchMock.mockReset();
});

describe("apiFetch", () => {
  it("returns parsed JSON on 200", async () => {
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ ok: true }), { status: 200 }));
    const result = await apiFetch<{ ok: boolean }>("/x");
    expect(result.ok).toBe(true);
  });

  it("throws ApiError with code and message from the backend error envelope", async () => {
    fetchMock.mockImplementation(
      async () =>
        new Response(
          JSON.stringify({ error: { code: "gitlab_auth_failed", message: "bad token" } }),
          { status: 502 },
        ),
    );
    await expect(apiFetch("/y")).rejects.toBeInstanceOf(ApiError);
    await expect(apiFetch("/y")).rejects.toMatchObject({
      message: "bad token",
      status: 502,
      code: "gitlab_auth_failed",
    });
  });
});
