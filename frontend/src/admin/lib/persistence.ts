/** Lưu và đồng bộ trạng thái điều hướng/bộ lọc/input của Web Admin qua URL hash + storage để F5 không mất ngữ cảnh. */

import type { AdminTab } from "../components/AdminShell";
import type { AgentMode } from "../components/AgentCompanion";

const VALID_TABS = new Set<AdminTab>(["overview", "cases", "feedback", "traces", "accounts", "cost", "settings"]);
const TAB_KEY = "tlc.admin.tab";
const AGENT_MODE_KEY = "tlc.admin.agentMode";
const LAW_CHECK_KEY = "tlc.admin.lawCheck";
const COPILOT_DRAFT_KEY = "tlc.admin.copilotDraft";
const COPILOT_MESSAGES_KEY = "tlc.admin.copilotMessages";
const COPILOT_WIDTH_KEY = "tlc.admin.copilotWidth";
const TRACES_KEY = "tlc.admin.traces";
const ACCOUNTS_KEY = "tlc.admin.accounts";
const FEEDBACK_KEY = "tlc.admin.feedback";

function parseHash(): { tab: AdminTab | null; params: URLSearchParams } {
  if (typeof window === "undefined") return { tab: null, params: new URLSearchParams() };
  const raw = window.location.hash.replace(/^#\/?/, "");
  if (!raw) return { tab: null, params: new URLSearchParams() };
  const [name, qs = ""] = raw.split("?", 2);
  const tab = VALID_TABS.has(name as AdminTab) ? (name as AdminTab) : null;
  return { tab, params: new URLSearchParams(qs) };
}

export function readAdminTab(): AdminTab {
  const { tab } = parseHash();
  if (tab) return tab;
  try {
    const saved = localStorage.getItem(TAB_KEY);
    if (saved && VALID_TABS.has(saved as AdminTab)) return saved as AdminTab;
  } catch {}
  return "overview";
}

export function syncAdminTab(tab: AdminTab, params?: URLSearchParams): void {
  try {
    localStorage.setItem(TAB_KEY, tab);
  } catch {}
  if (typeof window === "undefined") return;
  const qs = params && [...params.keys()].length > 0 ? `?${params.toString()}` : "";
  const nextHash = `#${tab}${qs}`;
  if (window.location.hash !== nextHash) {
    try {
      window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${nextHash}`);
    } catch {
      window.location.hash = nextHash;
    }
  }
}

export function readAgentMode(fallback: AgentMode): AgentMode {
  try {
    const saved = localStorage.getItem(AGENT_MODE_KEY);
    if (saved === "docked" || saved === "float" || saved === "collapsed") return saved;
  } catch {}
  return fallback;
}

export function saveAgentMode(mode: AgentMode): void {
  try {
    localStorage.setItem(AGENT_MODE_KEY, mode);
  } catch {}
}

export interface LawCheckPersisted {
  docId: string | null;
  filter: "all" | "attention" | "up_to_date" | "unchecked";
  query: string;
  provisionRef: string;
}

const VALID_FILTERS = new Set(["all", "attention", "up_to_date", "unchecked"]);

export function readLawCheckState(): LawCheckPersisted {
  let base: LawCheckPersisted = { docId: null, filter: "all", query: "", provisionRef: "" };
  try {
    const raw = sessionStorage.getItem(LAW_CHECK_KEY);
    if (raw) {
      const p = JSON.parse(raw) as Partial<LawCheckPersisted>;
      base = {
        docId: typeof p.docId === "string" && p.docId ? p.docId : null,
        filter: typeof p.filter === "string" && VALID_FILTERS.has(p.filter) ? (p.filter as LawCheckPersisted["filter"]) : "all",
        query: typeof p.query === "string" ? p.query : "",
        provisionRef: typeof p.provisionRef === "string" ? p.provisionRef : "",
      };
    }
  } catch {}
  const { tab, params } = parseHash();
  if (tab === "cases") {
    const doc = params.get("doc");
    const filter = params.get("filter");
    const q = params.get("q");
    if (doc) base.docId = doc;
    if (filter && VALID_FILTERS.has(filter)) base.filter = filter as LawCheckPersisted["filter"];
    if (q !== null) base.query = q;
  }
  return base;
}

export function saveLawCheckState(state: LawCheckPersisted): void {
  try {
    sessionStorage.setItem(LAW_CHECK_KEY, JSON.stringify(state));
  } catch {}
  const params = new URLSearchParams();
  if (state.docId) params.set("doc", state.docId);
  if (state.filter !== "all") params.set("filter", state.filter);
  if (state.query.trim()) params.set("q", state.query.trim());
  syncAdminTab("cases", params);
}

export function readCopilotDraft(): string {
  try {
    return sessionStorage.getItem(COPILOT_DRAFT_KEY) ?? "";
  } catch {
    return "";
  }
}

export function saveCopilotDraft(v: string): void {
  try {
    if (v) sessionStorage.setItem(COPILOT_DRAFT_KEY, v);
    else sessionStorage.removeItem(COPILOT_DRAFT_KEY);
  } catch {}
}

export function readCopilotMessages<T>(): T[] {
  try {
    const raw = sessionStorage.getItem(COPILOT_MESSAGES_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw) as unknown;
    return Array.isArray(parsed) ? (parsed as T[]) : [];
  } catch {
    return [];
  }
}

export function saveCopilotMessages<T>(messages: T[]): void {
  try {
    if (messages.length === 0) sessionStorage.removeItem(COPILOT_MESSAGES_KEY);
    else sessionStorage.setItem(COPILOT_MESSAGES_KEY, JSON.stringify(messages.slice(-50)));
  } catch {}
}

export const COPILOT_MIN_WIDTH = 320;
export const COPILOT_MAX_WIDTH = 680;
export const COPILOT_DEFAULT_WIDTH = 390;

export function clampCopilotWidth(w: number): number {
  const maxByViewport = typeof window !== "undefined" && window.innerWidth > 0
    ? Math.max(COPILOT_MIN_WIDTH, Math.min(COPILOT_MAX_WIDTH, Math.floor(window.innerWidth * 0.55)))
    : COPILOT_MAX_WIDTH;
  return Math.max(COPILOT_MIN_WIDTH, Math.min(maxByViewport, Math.round(w)));
}

export function readCopilotWidth(): number {
  try {
    const raw = localStorage.getItem(COPILOT_WIDTH_KEY);
    if (!raw) return COPILOT_DEFAULT_WIDTH;
    const n = Number(raw);
    if (Number.isFinite(n) && n >= COPILOT_MIN_WIDTH) return clampCopilotWidth(n);
  } catch {}
  return COPILOT_DEFAULT_WIDTH;
}

export function saveCopilotWidth(w: number): void {
  try {
    localStorage.setItem(COPILOT_WIDTH_KEY, String(clampCopilotWidth(w)));
  } catch {}
}

export function readTabStorage<T>(key: "traces" | "accounts" | "feedback", fallback: T): T {
  const storageKey = key === "traces" ? TRACES_KEY : key === "accounts" ? ACCOUNTS_KEY : FEEDBACK_KEY;
  try {
    const raw = sessionStorage.getItem(storageKey);
    if (!raw) return fallback;
    return { ...fallback, ...(JSON.parse(raw) as Partial<T>) };
  } catch {
    return fallback;
  }
}

export function saveTabStorage<T>(key: "traces" | "accounts" | "feedback", value: T): void {
  const storageKey = key === "traces" ? TRACES_KEY : key === "accounts" ? ACCOUNTS_KEY : FEEDBACK_KEY;
  try {
    sessionStorage.setItem(storageKey, JSON.stringify(value));
  } catch {}
}
