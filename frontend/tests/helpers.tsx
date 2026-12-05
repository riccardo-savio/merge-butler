import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { SWRConfig } from "swr";
import { vi } from "vitest";

type Handler = (path: string, init?: RequestInit) => unknown;

/** Stubs `fetch`: the handler gets the API path (no host) and returns a JSON body or a Response. */
export function mockFetch(handler: Handler) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const body = handler(url.replace(/^https?:\/\/[^/]+/, ""), init);
    return body instanceof Response ? body : new Response(JSON.stringify(body), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

export function apiError(status: number, message: string): Response {
  return new Response(JSON.stringify({ error: { code: "x", message } }), { status });
}

/** Paths of the requests made so far, in order. */
export function calledPaths(fetchMock: ReturnType<typeof mockFetch>): string[] {
  return fetchMock.mock.calls.map(([url]) => String(url).replace(/^https?:\/\/[^/]+/, ""));
}

/** Render with a fresh SWR cache, so tests never share data. */
export function renderWithSWR(ui: ReactElement) {
  const wrap = (node: ReactElement) => (
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>{node}</SWRConfig>
  );
  const result = render(wrap(ui));
  return { ...result, rerender: (next: ReactElement) => result.rerender(wrap(next)) };
}
