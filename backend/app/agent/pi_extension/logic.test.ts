import assert from "node:assert/strict";
import { test } from "node:test";

import { askPolicy, BLOCK_ALL_REASON, readConfig, TurnLimiter } from "./logic.ts";
import type { HookConfig } from "./logic.ts";

const cfg: HookConfig = { url: "http://127.0.0.1:8002", token: "tok123", timeoutMs: 200, maxTurns: 5 };
const call = { toolName: "bash", input: { command: "ls" }, cwd: "/tmp/wt" };

function reply(permissionDecision: unknown, reason?: string): typeof fetch {
  return (async () =>
    new Response(
      JSON.stringify({
        hookSpecificOutput: {
          hookEventName: "PreToolUse",
          permissionDecision,
          permissionDecisionReason: reason,
        },
      }),
      { status: 200 },
    )) as typeof fetch;
}

test("allow returns undefined", async () => {
  assert.equal(await askPolicy(cfg, call, reply("allow")), undefined);
});

test("deny blocks with the reason", async () => {
  const r = await askPolicy(cfg, call, reply("deny", "no way"));
  assert.deepEqual(r, { block: true, reason: "no way" });
});

test("unknown decision or missing field blocks", async () => {
  assert.equal((await askPolicy(cfg, call, reply("ask")))?.block, true);
  const empty = (async () => new Response("{}", { status: 200 })) as typeof fetch;
  assert.equal((await askPolicy(cfg, call, empty))?.block, true);
});

test("HTTP 500 blocks", async () => {
  const f = (async () => new Response("boom", { status: 500 })) as typeof fetch;
  const r = await askPolicy(cfg, call, f);
  assert.equal(r?.block, true);
  assert.ok(r?.reason);
});

test("invalid JSON blocks", async () => {
  const f = (async () => new Response("not json", { status: 200 })) as typeof fetch;
  assert.equal((await askPolicy(cfg, call, f))?.block, true);
});

test("network down blocks", async () => {
  const f = (async () => {
    throw new TypeError("fetch failed");
  }) as typeof fetch;
  assert.equal((await askPolicy(cfg, call, f))?.block, true);
});

test("hung API blocks within timeoutMs", async () => {
  const f = ((_url: unknown, init?: RequestInit) =>
    new Promise((_res, rej) => {
      init?.signal?.addEventListener("abort", () => rej(new Error("aborted")));
    })) as typeof fetch;
  const t0 = Date.now();
  const r = await askPolicy({ ...cfg, timeoutMs: 50 }, call, f);
  assert.equal(r?.block, true);
  assert.ok(Date.now() - t0 < 1000);
});

test("request carries driver, token and tool data", async () => {
  let seen: { url: string; init: RequestInit } | undefined;
  const f = (async (url: string, init: RequestInit) => {
    seen = { url, init };
    return reply("allow")(url, init);
  }) as unknown as typeof fetch;
  await askPolicy(cfg, call, f);
  assert.equal(seen?.url, "http://127.0.0.1:8002/hooks/pre-tool-use");
  assert.equal(seen?.init.method, "POST");
  assert.equal((seen?.init.headers as Record<string, string>)["X-Hook-Token"], "tok123");
  assert.deepEqual(JSON.parse(String(seen?.init.body)), {
    driver: "pi",
    hook_event_name: "PreToolUse",
    tool_name: "bash",
    tool_input: { command: "ls" },
    cwd: "/tmp/wt",
  });
});

test("readConfig parses the token file and env", () => {
  const c = readConfig(
    {
      MARA_HOOK_URL: "http://h:1/",
      MARA_HOOK_TOKEN_FILE: "/t",
      MARA_HOOK_TIMEOUT_MS: "1500",
      MARA_MAX_TURNS: "7",
    },
    (p) => (p === "/t" ? "X-Hook-Token: abc\n" : ""),
  );
  assert.deepEqual(c, { url: "http://h:1", token: "abc", timeoutMs: 1500, maxTurns: 7 });
});

test("readConfig defaults", () => {
  const c = readConfig(
    { MARA_HOOK_URL: "http://h", MARA_HOOK_TOKEN_FILE: "/t" },
    () => "X-Hook-Token: abc\n",
  );
  assert.equal(c.timeoutMs, 10000);
  assert.equal(c.maxTurns, 0);
});

test("readConfig throws without URL, token file or token", () => {
  assert.throws(() => readConfig({ MARA_HOOK_TOKEN_FILE: "/t" }, () => "X-Hook-Token: a"));
  assert.throws(() => readConfig({ MARA_HOOK_URL: "http://h" }, () => ""));
  assert.throws(() =>
    readConfig({ MARA_HOOK_URL: "http://h", MARA_HOOK_TOKEN_FILE: "/t" }, () => "garbage"),
  );
});

test("TurnLimiter reaches the limit", () => {
  const l = new TurnLimiter(2);
  assert.equal(l.exceeded, false);
  assert.equal(l.onTurnEnd(), false);
  assert.equal(l.onTurnEnd(), true);
  assert.equal(l.exceeded, true);
  assert.ok(BLOCK_ALL_REASON.length > 0);
});

test("TurnLimiter with max 0 is unlimited", () => {
  const l = new TurnLimiter(0);
  for (let i = 0; i < 100; i++) assert.equal(l.onTurnEnd(), false);
  assert.equal(l.exceeded, false);
});
