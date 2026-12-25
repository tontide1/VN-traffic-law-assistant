import type { CopilotRunEvent } from "../api/copilot";

export function pickString(data: Record<string, unknown>, keys: string[]): string | null {
  for (const key of keys) {
    const value = data[key];
    if (typeof value === "string" && value.trim()) return value;
    if (typeof value === "number") return String(value);
    if (value && typeof value === "object" && !Array.isArray(value)) {
      const nested = JSON.stringify(value);
      if (nested && nested !== "{}") return nested.length > 240 ? `${nested.slice(0, 237)}…` : nested;
    }
  }
  return null;
}

export function latestValue(events: CopilotRunEvent[], keys: string[]): string | null {
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const found = pickString(events[i].data, keys);
    if (found) return found;
  }
  return null;
}
