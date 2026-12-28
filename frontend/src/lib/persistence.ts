/** Lưu và đồng bộ trạng thái điều hướng/bản nháp của Chat App qua URL hash + storage để F5 không mất ngữ cảnh. */

export type ChatView = "landing" | "chat" | "documents";

export interface ChatRoute {
  view: ChatView;
  convId: string | null;
}

const VIEW_KEY = "tlc.view";
const ACTIVE_KEY = "tlc.activeId";
const DRAFTS_KEY = "tlc.drafts";
const PANEL_KEY = "tlc.panel";
const DOCS_Q_KEY = "tlc.docs.query";

export function loadActiveId(): string | null {
  try {
    const v = localStorage.getItem(ACTIVE_KEY);
    return v ? v : null;
  } catch {
    return null;
  }
}

export function readChatRoute(): ChatRoute {
  const rawHash = typeof window !== "undefined" ? window.location.hash.replace(/^#\/?/, "") : "";
  if (rawHash === "landing") return { view: "landing", convId: null };
  if (rawHash === "documents") return { view: "documents", convId: null };
  if (rawHash === "chat") return { view: "chat", convId: loadActiveId() };
  if (rawHash.startsWith("chat/")) {
    const id = decodeURIComponent(rawHash.slice(5)).trim();
    return { view: "chat", convId: id || null };
  }
  try {
    const saved = localStorage.getItem(VIEW_KEY);
    if (saved === "chat") return { view: "chat", convId: loadActiveId() };
    if (saved === "documents") return { view: "documents", convId: null };
  } catch {}
  return { view: "landing", convId: null };
}

export function syncChatRoute(view: ChatView, convId: string | null): void {
  try {
    localStorage.setItem(VIEW_KEY, view);
    if (convId) localStorage.setItem(ACTIVE_KEY, convId);
    else localStorage.removeItem(ACTIVE_KEY);
  } catch {}
  if (typeof window === "undefined") return;
  const nextHash =
    view === "landing"
      ? ""
      : view === "documents"
        ? "#documents"
        : convId
          ? `#chat/${encodeURIComponent(convId)}`
          : "#chat";
  if (window.location.hash !== nextHash) {
    try {
      window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${nextHash}`);
    } catch {
      window.location.hash = nextHash;
    }
  }
}

export function loadDrafts(): Map<string, string> {
  try {
    const raw = localStorage.getItem(DRAFTS_KEY);
    if (!raw) return new Map();
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    const map = new Map<string, string>();
    for (const [k, v] of Object.entries(parsed)) {
      if (typeof v === "string" && v.length > 0) map.set(k, v);
    }
    return map;
  } catch {
    return new Map();
  }
}

export function saveDrafts(map: Map<string, string>): void {
  try {
    const obj: Record<string, string> = {};
    for (const [k, v] of map.entries()) {
      if (v) obj[k] = v;
    }
    if (Object.keys(obj).length === 0) localStorage.removeItem(DRAFTS_KEY);
    else localStorage.setItem(DRAFTS_KEY, JSON.stringify(obj));
  } catch {}
}

export function loadPanelState(): { turnId: string; n: number } | null {
  try {
    const raw = sessionStorage.getItem(PANEL_KEY);
    if (!raw) return null;
    const p = JSON.parse(raw) as { turnId?: unknown; n?: unknown };
    if (typeof p.turnId === "string" && typeof p.n === "number" && p.n > 0) {
      return { turnId: p.turnId, n: p.n };
    }
  } catch {}
  return null;
}

export function savePanelState(panel: { turnId: string; n: number } | null): void {
  try {
    if (panel) sessionStorage.setItem(PANEL_KEY, JSON.stringify(panel));
    else sessionStorage.removeItem(PANEL_KEY);
  } catch {}
}

export function loadDocsQuery(): string {
  try {
    return sessionStorage.getItem(DOCS_Q_KEY) ?? "";
  } catch {
    return "";
  }
}

export function saveDocsQuery(q: string): void {
  try {
    if (q) sessionStorage.setItem(DOCS_Q_KEY, q);
    else sessionStorage.removeItem(DOCS_Q_KEY);
  } catch {}
}
