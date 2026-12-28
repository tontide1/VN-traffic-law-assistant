import { useCallback, useEffect, useState } from "react";
import { AdminShell, type AdminTab } from "./components/AdminShell";
import { AdminTabs } from "./components/AdminTabs";
import { AgentCompanion, type AgentMode } from "./components/AgentCompanion";
import { LawCheckPage } from "./pages/LawCheckPage";
import { LoginScreen } from "./components/LoginScreen";
import { CopilotProvider, useCopilot } from "./lib/copilot-controller";
import { setSessionExpiredHandler, ApiError } from "./lib/api";
import { readAdminTab, readAgentMode, saveAgentMode, syncAdminTab } from "./lib/persistence";
import { endSession, readSession, type AdminSession } from "./lib/session";
import { ADMIN_THEME_KEY, applyTheme, switchTheme } from "../lib/theme";

/** Theme riêng của app quản trị, độc lập với app chat (không đồng bộ chéo). */
const savedTheme = () => {
  try {
    const saved = localStorage.getItem(ADMIN_THEME_KEY);
    if (saved === "dark" || saved === "light") return saved;
  } catch {}
  // jsdom (test) không có matchMedia: thiếu thì coi như giao diện sáng.
  return window.matchMedia?.("(prefers-color-scheme: dark)")?.matches ? "dark" : "light";
};

const isDesktop = () => {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return true;
  return window.matchMedia("(min-width: 1024px)").matches;
};

function AdminWorkspace({
  session,
  tab,
  setTab,
  onLogout,
  dark,
  onTheme,
  agentMode,
  setAgentMode,
}: {
  session: AdminSession;
  tab: AdminTab;
  setTab: (tab: AdminTab) => void;
  onLogout: () => void;
  dark: boolean;
  onTheme: (e: { clientX: number; clientY: number }) => void;
  agentMode: AgentMode;
  setAgentMode: (mode: AgentMode | ((prev: AgentMode) => AgentMode)) => void;
}) {
  const copilot = useCopilot();
  const toggleAgent = () => setAgentMode((mode) => (mode === "docked" ? "collapsed" : "docked"));
  return (
    <AdminShell
      email={session.email}
      tab={tab}
      onTab={setTab}
      onLogout={onLogout}
      dark={dark}
      onTheme={onTheme}
      budget={copilot.budget}
      budgetWarn={copilot.budgetWarn}
      budgetBlocked={copilot.budgetBlocked}
      budgetTitle={copilot.runGate ?? undefined}
      agentMode={agentMode}
      onToggleAgent={toggleAgent}
      companion={<AgentCompanion mode={agentMode} onModeChange={setAgentMode} activeTab={tab} />}
    >
      {tab === "cases" ? (
        <LawCheckPage onRefreshBudget={copilot.refreshBudget} refreshKey={copilot.lawCheckRevision} />
      ) : (
        <AdminTabs
          tab={tab}
          navigation={copilot.navigation}
          onContext={copilot.setTabContext}
          me={session.email}
          role={session.role}
          onInvestigate={(kind, id) => copilot.openFromFeedback(kind, id)}
        />
      )}
    </AdminShell>
  );
}

export function AdminApp() {
  const [session, setSession] = useState<AdminSession | null>(null);
  const [checking, setChecking] = useState(true);
  const [notice, setNotice] = useState<string | null>(null);
  const [tab, setTab] = useState<AdminTab>(readAdminTab);
  const [logoutState, setLogoutState] = useState<"pending" | "error" | null>(null);
  const [dark, setDark] = useState(() => savedTheme() === "dark");
  const [agentMode, setAgentMode] = useState<AgentMode>(() => readAgentMode(isDesktop() ? "docked" : "collapsed"));

  useEffect(() => { applyTheme(dark, ADMIN_THEME_KEY); }, [dark]);
  useEffect(() => { if (session) syncAdminTab(tab); }, [session, tab]);
  useEffect(() => { saveAgentMode(agentMode); }, [agentMode]);
  // Toggle theme riêng của admin (lib/theme), không đụng khóa của app chat.
  const onTheme = (e: { clientX: number; clientY: number }) => { const next = !dark; switchTheme(e, next, ADMIN_THEME_KEY); setDark(next); };
  useEffect(() => {
    setSessionExpiredHandler(() => setSession(null));
    return () => setSessionExpiredHandler(null);
  }, []);
  // Màn hình nhỏ (< lg) tự chuyển khỏi chế độ ghim cột sang bóng bóng nổi/thu gọn.
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mql = window.matchMedia("(min-width: 1024px)");
    const onChange = () => {
      if (!mql.matches) setAgentMode((mode) => (mode === "docked" ? "collapsed" : mode));
    };
    onChange();
    if (typeof mql.addEventListener === "function") {
      mql.addEventListener("change", onChange);
      return () => mql.removeEventListener("change", onChange);
    }
  }, []);
  // Danh tính lấy từ GET /api/admin/session: cookie quản trị (path=/api/admin) không đi tới /api/auth/me.
  useEffect(() => {
    readSession()
      .then(setSession)
      .catch((e: unknown) => {
        // 403 = còn cookie quản trị nhưng tài khoản đã bị thu quyền: im lặng ở đây thì người
        // dùng chỉ thấy form đăng nhập trống, trái spec "403 ⇒ thông báo không có quyền".
        if (e instanceof ApiError && e.status === 403)
          setNotice("Tài khoản này không có quyền quản trị.");
        setSession(null);
      })
      .finally(() => setChecking(false));
  }, []);

  const logout = useCallback(() => {
    if (logoutState === "pending") return;
    setLogoutState("pending");
    endSession().then(() => setSession(null)).catch(() => setLogoutState("error"));
  }, [logoutState]);

  if (checking) {
    return <p className="min-h-dvh flex items-center justify-center text-[14px] text-ink-soft">Đang kiểm tra phiên…</p>;
  }
  if (!session)
    return (
      <LoginScreen
        onDone={(s) => {
          setLogoutState(null);
          setTab(readAdminTab());
          setNotice(null);
          setSession(s);
        }}
        notice={notice}
        onAttempt={() => setNotice(null)}
        dark={dark}
        onTheme={onTheme}
      />
    );
  return (
    <CopilotProvider activeTab={tab} onTabChange={(next) => setTab(next as AdminTab)}>
      {logoutState && <p role={logoutState === "error" ? "alert" : "status"} className="fixed z-50 top-16 left-1/2 -translate-x-1/2 rounded-xl bg-surface shadow-xl p-3 text-sm text-ink">
        {logoutState === "pending" ? "Đang đăng xuất…" : <>Chưa đăng xuất được. <button className="underline" onClick={logout}>Thử lại</button></>}
      </p>}
      <AdminWorkspace
        session={session}
        tab={tab}
        setTab={setTab}
        onLogout={logout}
        dark={dark}
        onTheme={onTheme}
        agentMode={agentMode}
        setAgentMode={setAgentMode}
      />
    </CopilotProvider>
  );
}
