import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AuthModal, ProfileModal, SettingsModal } from "./components/AccountModal";
import { Composer } from "./components/Composer";
import { ConsentPage } from "./components/ConsentPage";
import { DocumentsView } from "./components/DocumentsView";
import { GuideModal } from "./components/GuideModal";
import { Home } from "./components/Home";
import { LandingPage } from "./components/LandingPage";
import { Panel } from "./components/Panel";
import { Sidebar } from "./components/Sidebar";
import { Topbar } from "./components/Topbar";
import { TurnBookmarks } from "./components/TurnBookmarks";
import { TurnView } from "./components/TurnView";
import { type Account, fetchConversations, fetchMe, fetchTurns, logout } from "./lib/account";
import { THEME_KEY, applyTheme, switchTheme } from "./lib/theme";
import { displayOrder } from "./lib/answerText";
import { loadHistory, saveHistory } from "./lib/history";
import {
  type ChatView,
  loadDrafts,
  loadPanelState,
  readChatRoute,
  saveDrafts,
  savePanelState,
  syncChatRoute,
} from "./lib/persistence";
import { ApiError, postChat } from "./lib/sse";
import { abortTurn, applyEvent, historyPayload, httpErrorReason, newTurn } from "./lib/turn";
import type { Conversation, Turn } from "./lib/types";

const SIDEBAR_KEY = "tlc.sidebar";
const initialTheme = () => { try { return localStorage.getItem(THEME_KEY) === "dark"; } catch { return false; } };
const initialSidebar = () => { try { return localStorage.getItem(SIDEBAR_KEY) !== "0"; } catch { return true; } };

// Lượt còn "pending" trong localStorage = trang bị đóng giữa chừng: coi như mất kết nối.
const restore = () => loadHistory().map((c) => ({ ...c, turns: c.turns.map((t) => abortTurn(t, "mat_ket_noi")) }));

export function App() {
  const path = window.location.pathname;
  const isConsent = path === "/mcp-consent" || path === "/mcp-consent/";
  useEffect(() => {
    if (isConsent) applyTheme(initialTheme());
  }, [isConsent]);
  if (isConsent) return <ConsentPage />;
  return <ChatApp />;
}

function ChatApp() {
  const initialRoute = useMemo(readChatRoute, []);
  const [convs, setConvs] = useState<Conversation[]>(restore);
  const [activeId, setActiveId] = useState<string | null>(() => {
    if (!initialRoute.convId) return null;
    const restored = restore();
    return restored.some((c) => c.id === initialRoute.convId) ? initialRoute.convId : initialRoute.convId;
  });
  const [busy, setBusy] = useState(false);
  const [panel, setPanel] = useState<{ turnId: string; n: number } | null>(loadPanelState);
  const [guide, setGuide] = useState(false);
  const [menu, setMenu] = useState(false);
  const [dark, setDark] = useState(initialTheme);
  const [sidebarOpen, setSidebarOpen] = useState(initialSidebar);
  const [account, setAccount] = useState<Account | null>(null);
  const [history, setHistory] = useState<"loading" | "error" | null>(null);
  const [reading, setReading] = useState<"loading" | "error" | null>(null);
  const [logoutState, setLogoutState] = useState<"pending" | "error" | null>(null);
  const historyRequest = useRef(0);
  const turnRequest = useRef(0);
  const pendingConvIdRef = useRef<string | null>(initialRoute.convId);
  const drafts = useRef<Map<string, string>>(loadDrafts());
  const [authModal, setAuthModal] = useState(false);
  const [profileModal, setProfileModal] = useState(false);
  const [settingsModal, setSettingsModal] = useState(false);
  const [view, setView] = useState<ChatView>(initialRoute.view);
  const [focusTrace, setFocusTrace] = useState<number | null>(null);
  const [activeTurnId, setActiveTurnId] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => { applyTheme(dark); }, [dark]);
  // Wipe tròn từ điểm bấm (lib/theme); state đổi ở đây, DOM/storage trong helper.
  const onTheme = (e: { clientX: number; clientY: number }) => { const next = !dark; switchTheme(e, next); setDark(next); };
  useEffect(() => { try { localStorage.setItem(SIDEBAR_KEY, sidebarOpen ? "1" : "0"); } catch {} }, [sidebarOpen]);
  // Đồng bộ view + activeId ra URL hash & localStorage để F5 khôi phục đúng trang/cuộc trò chuyện.
  useEffect(() => { syncChatRoute(view, activeId); }, [view, activeId]);
  useEffect(() => { savePanelState(panel); }, [panel]);
  const persistDrafts = useCallback(() => { saveDrafts(drafts.current); }, []);
  // Tài khoản: lịch sử ở PG, không ghi đè lịch sử khách trong localStorage (spec: không đồng bộ).
  useEffect(() => { if (!busy && !account) saveHistory(convs); }, [convs, busy, account]);

  const loadHistoryList = useCallback(async () => {
    const request = ++historyRequest.current;
    setHistory("loading");
    try {
      const list = await fetchConversations();
      if (request !== historyRequest.current) return;
      setConvs(current => {
        const known = new Set(current.map(c => c.serverId));
        return [...current, ...list.filter(c => !known.has(c.serverId))];
      });
      const wanted = pendingConvIdRef.current;
      if (wanted) {
        const matched = list.find(c => c.id === wanted || String(c.serverId) === wanted);
        pendingConvIdRef.current = null;
        if (matched) {
          setActiveId(matched.id);
          if (matched.serverId && !matched.turns.length) {
            const tReq = ++turnRequest.current;
            setReading("loading");
            fetchTurns(matched.serverId).then((turns) => {
              if (tReq !== turnRequest.current) return;
              setConvs(cs => cs.map(x => x.id === matched.id ? { ...x, turns } : x));
              setReading(null);
            }).catch(() => {
              if (tReq === turnRequest.current) setReading("error");
            });
          }
        }
      }
      setHistory(null);
    } catch {
      if (request === historyRequest.current) setHistory("error");
    }
  }, []);

  const enter = useCallback((a: Account | null, preserveRoute = false) => {
    ++historyRequest.current;
    ++turnRequest.current;
    if (!preserveRoute) {
      drafts.current.clear();
      saveDrafts(drafts.current);
      setActiveId(null);
      setPanel(null);
      pendingConvIdRef.current = null;
    }
    setReading(null);
    setHistory(null);
    setLogoutState(null);
    setAccount(a);
    setView((prev) => {
      if (preserveRoute && prev === "documents") return "documents";
      if (preserveRoute && prev === "landing" && window.location.hash === "#landing") return "landing";
      return "chat";
    });
    setConvs(a ? [] : restore());
    if (a) void loadHistoryList();
  }, [loadHistoryList]);
  useEffect(() => { fetchMe().then((a) => { if (a) void enter(a, true); }); }, [enter]);

  const active = convs.find((c) => c.id === activeId) ?? null;
  useEffect(() => { bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [active?.turns]);
  // Cuộn tới lượt vừa mở từ kết quả tìm kiếm; khai báo sau effect cuộn đáy để thắng khi turns vừa nạp xong.
  useEffect(() => {
    if (focusTrace == null) return;
    const el = document.querySelector(`[data-turn-trace="${focusTrace}"]`);
    if (!el) return;
    el.scrollIntoView({ block: "start" });
    setFocusTrace(null);
  }, [focusTrace, active?.turns]);

  const syncActiveTurn = useCallback(() => {
    const container = scrollRef.current;
    if (!container || !active?.turns.length) return;
    const cTop = container.getBoundingClientRect().top;
    const threshold = cTop + container.clientHeight * 0.4;
    const nodes = container.querySelectorAll<HTMLElement>("[data-turn-id]");
    let current: string | null = active.turns[0].id;
    for (const el of nodes) {
      if (el.getBoundingClientRect().top <= threshold) {
        current = el.dataset.turnId ?? current;
      } else {
        break;
      }
    }
    setActiveTurnId(current);
  }, [active?.turns]);

  useEffect(() => {
    const turns = active?.turns;
    if (!turns?.length) {
      setActiveTurnId(null);
      return;
    }
    setActiveTurnId(turns[turns.length - 1].id);
  }, [activeId, active?.turns.length]);

  const jumpToTurn = useCallback((turnId: string) => {
    const el = scrollRef.current?.querySelector<HTMLElement>(`[data-turn-id="${turnId}"]`);
    if (!el) return;
    el.scrollIntoView({ behavior: "smooth", block: "start" });
    setActiveTurnId(turnId);
  }, []);

  const patchTurn = useCallback((cid: string, tid: string, fn: (t: Turn) => Turn) =>
    setConvs((cs) => cs.map((c) => c.id !== cid ? c : { ...c, updatedAt: Date.now(), turns: c.turns.map((t) => t.id === tid ? fn(t) : t) })), []);

  const send = useCallback(async (question: string, forceNew = false) => {
    if (busy) return;
    setView("chat");
    const turn = newTurn(question);
    let cid = forceNew ? null : activeId;
    const prior = cid ? (convs.find((c) => c.id === cid)?.turns ?? []) : [];
    if (!cid) {
      cid = crypto.randomUUID();
      const conv: Conversation = { id: cid, title: question.length > 48 ? question.slice(0, 47) + "…" : question, updatedAt: Date.now(), turns: [turn] };
      setConvs((cs) => [conv, ...cs]);
      setActiveId(cid);
    } else {
      setConvs((cs) => cs.map((c) => c.id === cid ? { ...c, updatedAt: Date.now(), turns: [...c.turns, turn] } : c));
    }
    setBusy(true);
    setPanel(null);
    const ac = new AbortController();
    abortRef.current = ac;
    const id = cid;
    try {
      const serverId = convs.find((c) => c.id === id)?.serverId;
      const body = account ? { question, history: [], conversation_id: serverId } : { question, history: historyPayload(prior) };
      for await (const ev of postChat(body, ac.signal)) {
        patchTurn(id, turn.id, (t) => applyEvent(t, ev));
        if (ev.event === "done" && ev.data.conversation_id) {
          const sid = ev.data.conversation_id;
          setConvs((cs) => cs.map((c) => c.id === id ? { ...c, serverId: sid } : c));
        }
        if (ev.event === "done") break; // `done` là sự kiện cuối của hợp đồng: không đợi server đóng kết nối
      }
      patchTurn(id, turn.id, (t) => abortTurn(t, "mat_ket_noi")); // hết stream mà chưa có `done`
    } catch (e) {
      if (ac.signal.aborted) patchTurn(id, turn.id, (t) => abortTurn(t, "da_dung"));
      else patchTurn(id, turn.id, (t) => ({ ...abortTurn(t, "mat_ket_noi"), errorReason: httpErrorReason(e) }));
    } finally {
      abortRef.current = null;
      setBusy(false);
    }
  }, [account, activeId, busy, convs, patchTurn]);

  const rate = (tid: string, r: 1 | -1) => active && patchTurn(active.id, tid, (t) => ({ ...t, rating: r }));
  const panelTurn = useMemo(() => active?.turns.find((t) => t.id === panel?.turnId), [active, panel]);
  const last = active?.turns[active.turns.length - 1];
  const locked = last?.status === "budget" && new Date(active!.updatedAt).toDateString() === new Date().toDateString();
  const open = (id: string | null) => {
    const request = ++turnRequest.current;
    setReading(null);
    setActiveId(id); setPanel(null); setMenu(false); setView("chat");
    const c = convs.find((x) => x.id === id);
    if (c?.serverId && !c.turns.length) {
      setReading("loading");
      fetchTurns(c.serverId).then((turns) => {
        if (request !== turnRequest.current) return;
        setConvs(cs => cs.map(x => x.id === id ? { ...x, turns } : x));
        setReading(null);
      }).catch(() => {
        if (request === turnRequest.current) setReading("error");
      });
    }
  };
  // `id` có thể là id hội thoại trên máy chủ (tài khoản) hoặc id local (khách).
  const openAt = (id: string, traceId: number | null) => {
    setFocusTrace(traceId);
    open(id);
  };
  const signOut = async () => {
    if (logoutState === "pending") return;
    setLogoutState("pending");
    try {
      await logout();
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 401)) {
        setLogoutState("error");
        return;
      }
    }
    abortRef.current?.abort();
    enter(null);
  };
  const sidebar = <Sidebar list={convs} activeId={activeId} account={account}
    onNew={() => open(null)} onOpen={open} onOpenAt={openAt}
    onClose={() => setMenu(false)}
    onLogin={() => { setAuthModal(true); setMenu(false); }}
    onProfile={() => { setProfileModal(true); setMenu(false); }}
    onSettings={() => { setSettingsModal(true); setMenu(false); }}
    onHelp={() => { setGuide(true); setMenu(false); }}
    onLogout={() => { setMenu(false); signOut(); }} />;

  if (view === "landing") {
    return (
      <LandingPage
        dark={dark}
        onTheme={onTheme}
        onStartChat={() => setView("chat")}
        onAskSample={(q) => void send(q, true)}
        onOpenDocuments={() => setView("documents")}
      />
    );
  }

  return (
    <div className="h-dvh w-screen overflow-hidden flex">
      <div
        className={`hidden lg:flex h-full shrink-0 overflow-hidden transition-[width] duration-[280ms] ease-[cubic-bezier(0.22,1,0.36,1)] ${
          sidebarOpen ? "w-[280px]" : "w-0"
        }`}
        aria-hidden={!sidebarOpen}
        inert={!sidebarOpen}
      >
        <div
          className={`w-[280px] h-full shrink-0 transition-[transform,opacity] duration-[280ms] ease-[cubic-bezier(0.22,1,0.36,1)] ${
            sidebarOpen ? "translate-x-0 opacity-100" : "-translate-x-6 opacity-0 pointer-events-none"
          }`}
        >
          {sidebar}
        </div>
      </div>
      {menu && (
        <div className="fixed inset-0 z-30 lg:hidden flex">
          {sidebar}
          <div className="flex-1 bg-[#2E3E58]/30 animate-scrim" onClick={() => setMenu(false)} role="presentation" />
        </div>
      )}
      <main className="flex-1 h-full flex flex-col bg-dot-grid min-w-0">
        <Topbar title={active?.title ?? null} dark={dark} onGuide={() => setGuide(true)} onTheme={onTheme} onMenu={() => setMenu(true)}
          onDocuments={() => { setView("documents"); setPanel(null); setMenu(false); }}
          onLanding={() => { setView("landing"); setPanel(null); setMenu(false); }}
          sidebarOpen={sidebarOpen} onSidebar={() => setSidebarOpen((v) => !v)} />
        {logoutState && <p role={logoutState === "error" ? "alert" : "status"} className="p-3 text-center text-sm bg-surface">
          {logoutState === "pending" ? "Đang đăng xuất…" : <><span className="text-err">Chưa đăng xuất được.</span> <button className="underline" onClick={signOut}>Thử lại</button></>}
        </p>}
        {history && <p role={history === "error" ? "alert" : "status"} className="p-3 text-center text-sm text-ink-soft">
          {history === "loading" ? "Đang tải lịch sử…" : <>Không tải được lịch sử. <button className="underline" onClick={loadHistoryList}>Thử lại</button></>}
        </p>}
        {view === "documents" ? (
          <div className="flex-1 overflow-y-auto overflow-x-hidden animate-tab-in">
            <DocumentsView onBack={() => setView("chat")} />
          </div>
        ) : active && reading ? (
          <p role={reading === "error" ? "alert" : "status"} className="m-auto text-sm text-ink-soft">
            {reading === "loading" ? "Đang tải hội thoại…" : <>Không tải được hội thoại. <button className="underline" onClick={() => open(active.id)}>Thử lại</button></>}
          </p>
        ) : active ? (
          <>
            <div className="relative flex-1 min-h-0 flex flex-col animate-tab-in">
              <div ref={scrollRef} onScroll={syncActiveTurn} className="flex-1 overflow-y-auto overflow-x-hidden">
                <div className="max-w-[980px] mx-auto px-4 sm:px-6 pt-5 pb-6 flex flex-col gap-7">
                  {active.turns.map((t) => (
                    // flex-col: `self-end` của bong bóng câu hỏi chỉ có tác dụng khi lượt là flex container.
                    <div key={t.id} data-turn-id={t.id} data-turn-trace={t.traceId ?? undefined} className="flex flex-col">
                      <TurnView t={t} activeN={panel?.turnId === t.id ? panel.n : null}
                        onCite={(n) => setPanel({ turnId: t.id, n })} onRetry={send} onAsk={send} onRated={(r) => rate(t.id, r)} />
                    </div>
                  ))}
                  <div ref={bottomRef} />
                </div>
              </div>
              <TurnBookmarks turns={active.turns} activeId={activeTurnId} onJump={jumpToTurn} />
            </div>
            <div className="shrink-0 px-4 sm:px-6 pb-4 max-w-[980px] mx-auto w-full">
              <Composer key={active.id} drafts={drafts.current} draftId={active.id} onDraftChange={persistDrafts} placeholder={locked ? "Tạm ngừng nhận câu hỏi đến hết hôm nay" : "Hỏi tiếp về luật giao thông…"} busy={busy} locked={!!locked} onSend={send} onStop={() => abortRef.current?.abort()} />
            </div>
          </>
        ) : (
          <div className="flex-1 overflow-y-auto overflow-x-hidden animate-tab-in">
            <div className="flex flex-col items-center px-4 sm:px-6 max-w-[820px] mx-auto w-full pb-6 sm:pt-[6vh]">
              <Home onAsk={send} disabled={busy} composer={
                <Composer key={account?.email ?? "guest"} drafts={drafts.current} onDraftChange={persistDrafts} placeholder="Bạn muốn hỏi gì về luật giao thông?" busy={busy} locked={false} onSend={send} onStop={() => abortRef.current?.abort()} note={false} />} />
              <p className="mt-5 text-center text-[13.5px] text-ink-mute">AI có thể sai — hãy đối chiếu trực tiếp căn cứ pháp lý.</p>
            </div>
          </div>
        )}
      </main>
      {panel && panelTurn && <Panel chunks={panelTurn.chunks} n={panel.n} onN={(n) => setPanel({ ...panel, n })} onClose={() => setPanel(null)} order={displayOrder(panelTurn.text, panelTurn.chunks.length)} />}
      {guide && <GuideModal onClose={() => setGuide(false)} />}
      {authModal && !account && <AuthModal onClose={() => setAuthModal(false)} onDone={(a) => { setAuthModal(false); void enter(a); }} />}
      {profileModal && account && <ProfileModal account={account} onClose={() => setProfileModal(false)} onSaved={setAccount} />}
      {settingsModal && account && <SettingsModal account={account} onClose={() => setSettingsModal(false)}
        onLogout={() => { setSettingsModal(false); signOut(); }} />}
    </div>
  );
}
