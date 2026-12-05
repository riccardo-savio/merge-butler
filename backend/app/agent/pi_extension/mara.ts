// MaRa extension for Pi: registers the 7 tools (Pi runs with --no-builtin-tools) and asks
// MaRa's /hooks/pre-tool-use before every tool call, failing closed.
import { readFileSync } from "node:fs";

import {
  createBashToolDefinition,
  createEditToolDefinition,
  createFindToolDefinition,
  createGrepToolDefinition,
  createLsToolDefinition,
  createReadToolDefinition,
  createWriteToolDefinition,
} from "@mariozechner/pi-coding-agent";
import type { ExtensionAPI } from "@mariozechner/pi-coding-agent";

import { askPolicy, BLOCK_ALL_REASON, notify, readConfig, TurnLimiter } from "./logic.ts";

export default function (pi: ExtensionAPI): void {
  // A bad config throws here: the extension fails to load and the agent has no tools.
  const cfg = readConfig(process.env, (p) => readFileSync(p, "utf8"));
  // Not inherited by the agent's bash children (the token file path above all).
  for (const name of ["MARA_HOOK_URL", "MARA_HOOK_TOKEN_FILE", "MARA_HOOK_TIMEOUT_MS", "MARA_MAX_TURNS"]) {
    delete process.env[name];
  }
  const cwd = process.cwd();
  const limiter = new TurnLimiter(cfg.maxTurns);
  // tool_execution_end carries no arguments: remember them from tool_call for the audit.
  const inputs = new Map<string, unknown>();

  pi.registerTool(createReadToolDefinition(cwd));
  pi.registerTool(createBashToolDefinition(cwd));
  pi.registerTool(createEditToolDefinition(cwd));
  pi.registerTool(createWriteToolDefinition(cwd));
  pi.registerTool(createGrepToolDefinition(cwd));
  pi.registerTool(createFindToolDefinition(cwd));
  pi.registerTool(createLsToolDefinition(cwd));

  pi.on("tool_call", async (event) => {
    if (limiter.exceeded) return { block: true, reason: BLOCK_ALL_REASON };
    inputs.set(event.toolCallId, event.input);
    return askPolicy(cfg, { toolName: event.toolName, input: event.input, cwd });
  });

  pi.on("tool_execution_end", async (event) => {
    const toolInput = inputs.get(event.toolCallId);
    inputs.delete(event.toolCallId);
    notify(cfg, "/hooks/post-tool-use", {
      driver: "pi",
      hook_event_name: "PostToolUse",
      tool_name: event.toolName,
      tool_input: toolInput,
      is_error: event.isError,
      tool_response: event.result,
      cwd,
    });
  });

  pi.on("turn_end", async (_event, ctx) => {
    if (limiter.onTurnEnd()) {
      ctx.abort();
      notify(cfg, "/hooks/stop", { driver: "pi", hook_event_name: "Stop", reason: "max_turns", cwd });
    }
  });

  pi.on("agent_end", async () => {
    notify(cfg, "/hooks/stop", { driver: "pi", hook_event_name: "Stop", cwd });
  });
}
