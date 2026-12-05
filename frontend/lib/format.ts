/** Compact relative time in Italian ("3 min fa", "2 h fa", "4 g fa"). */
export function timeAgo(iso: string | null, now: Date = new Date()): string {
  if (!iso) return "mai";
  const seconds = Math.max(0, Math.round((now.getTime() - new Date(iso).getTime()) / 1000));
  if (seconds < 60) return `${seconds} s fa`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min fa`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h fa`;
  return `${Math.floor(seconds / 86400)} g fa`;
}

export function duration(start: string | null, end: string | null, now: Date = new Date()): string {
  if (!start) return "–";
  const ms = (end ? new Date(end) : now).getTime() - new Date(start).getTime();
  const seconds = Math.max(0, Math.round(ms / 1000));
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
}

export function formatTokens(value: number | null): string {
  if (value === null) return "–";
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}k`;
  return String(value);
}

/** "pushato" -> "Pushato": status labels read as titles on chips. */
export function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}
