// Pure logic of the MaRa extension for Pi. No runtime dependencies, so it runs under
// plain `node --test`. Only erasable TypeScript syntax (Node native type stripping).

export interface HookConfig {
  url: string;
  token: string;
  timeoutMs: number;
  maxTurns: number;
}

export interface PolicyCall {
  toolName: string;
  input: unknown;
  cwd: string;
}

export type Block = { block: true; reason: string };

export const BLOCK_ALL_REASON = "MaRa: limite di turni raggiunto, tool non consentiti";
const UNREACHABLE_REASON = "MaRa: orchestratore non raggiungibile";
const DEFAULT_TIMEOUT_MS = 10000;

/** Read the hook configuration from the environment; throws when it is incomplete. */
export function readConfig(
  env: Record<string, string | undefined>,
  readFile: (path: string) => string,
): HookConfig {
  const url = env.MARA_HOOK_URL?.trim().replace(/\/+$/, "");
  if (!url) throw new Error("MARA_HOOK_URL mancante");
  const tokenFile = env.MARA_HOOK_TOKEN_FILE;
  if (!tokenFile) throw new Error("MARA_HOOK_TOKEN_FILE mancante");
  // The file written by MaRa contains exactly "X-Hook-Token: <token>\n".
  const match = /^\s*X-Hook-Token:\s*(\S+)\s*$/i.exec(readFile(tokenFile));
  if (!match?.[1]) throw new Error("token hook non valido");
  const timeoutMs = Number.parseInt(env.MARA_HOOK_TIMEOUT_MS ?? "", 10);
  const maxTurns = Number.parseInt(env.MARA_MAX_TURNS ?? "", 10);
  return {
    url,
    token: match[1],
    timeoutMs: timeoutMs > 0 ? timeoutMs : DEFAULT_TIMEOUT_MS,
    maxTurns: maxTurns > 0 ? maxTurns : 0, // 0 = no limit
  };
}

function headers(cfg: HookConfig): Record<string, string> {
  return { "Content-Type": "application/json", "X-Hook-Token": cfg.token };
}

/**
 * Ask MaRa whether a tool call is allowed. Returns undefined only on an explicit "allow";
 * every failure (network, timeout, HTTP error, bad JSON, unknown decision) blocks.
 */
export async function askPolicy(
  cfg: HookConfig,
  call: PolicyCall,
  fetchImpl: typeof fetch = fetch,
): Promise<Block | undefined> {
  try {
    const res = await fetchImpl(`${cfg.url}/hooks/pre-tool-use`, {
      method: "POST",
      headers: headers(cfg),
      body: JSON.stringify({
        driver: "pi",
        hook_event_name: "PreToolUse",
        tool_name: call.toolName,
        tool_input: call.input,
        cwd: call.cwd,
      }),
      signal: AbortSignal.timeout(cfg.timeoutMs),
    });
    if (!res.ok) return { block: true, reason: `${UNREACHABLE_REASON} (HTTP ${res.status})` };
    const data = (await res.json()) as {
      hookSpecificOutput?: { permissionDecision?: unknown; permissionDecisionReason?: unknown };
    };
    const out = data?.hookSpecificOutput;
    if (out?.permissionDecision === "allow") return undefined;
    const reason = typeof out?.permissionDecisionReason === "string" ? out.permissionDecisionReason : "";
    return { block: true, reason: reason || "MaRa: tool non consentito dalla policy" };
  } catch {
    return { block: true, reason: UNREACHABLE_REASON };
  }
}

/** Fire-and-forget audit notification; never throws and never blocks the agent. */
export function notify(
  cfg: HookConfig,
  path: string,
  body: unknown,
  fetchImpl: typeof fetch = fetch,
): void {
  try {
    fetchImpl(`${cfg.url}${path}`, {
      method: "POST",
      headers: headers(cfg),
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(cfg.timeoutMs),
    }).catch(() => {});
  } catch {
    // ignore
  }
}

/** Counts turns; max <= 0 means unlimited. */
export class TurnLimiter {
  private readonly max: number;
  private turns = 0;

  constructor(max: number) {
    this.max = max;
  }

  /** Returns true when the limit has been reached. */
  onTurnEnd(): boolean {
    this.turns += 1;
    return this.exceeded;
  }

  get exceeded(): boolean {
    return this.max > 0 && this.turns >= this.max;
  }
}
