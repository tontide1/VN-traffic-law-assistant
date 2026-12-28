import {
  Activity,
  Bot,
  LayoutDashboard,
  LogOut,
  MessageSquare,
  Moon,
  Scale,
  Settings,
  ShieldCheck,
  Sun,
  Users,
  Wallet,
} from "lucide-react";
import type { ReactNode } from "react";
import { Brand } from "./Brand";
import type { CopilotBudget } from "../api/copilot";

/** Bảy tab quản trị trên thanh điều hướng ngang (Mẫu 2 đã chốt). */
export const ADMIN_TABS = [
  ["overview", "Tổng quan", LayoutDashboard],
  ["cases", "Kiểm tra luật", Scale],
  ["feedback", "Phản hồi", MessageSquare],
  ["traces", "Trace", Activity],
  ["accounts", "Tài khoản", Users],
  ["cost", "Chi phí", Wallet],
  ["settings", "Cấu hình", Settings],
] as const;

export type AdminTab = (typeof ADMIN_TABS)[number][0];

interface Props {
  email: string;
  tab: AdminTab;
  onTab: (tab: AdminTab) => void;
  onLogout: () => void;
  dark: boolean;
  onTheme: (e: { clientX: number; clientY: number }) => void;
  budget?: CopilotBudget | null;
  budgetWarn?: boolean;
  budgetBlocked?: boolean;
  budgetTitle?: string;
  agentMode?: "docked" | "float" | "collapsed";
  onToggleAgent?: () => void;
  companion?: ReactNode;
  children?: ReactNode;
}

export function AdminShell({
  email,
  tab,
  onTab,
  onLogout,
  dark,
  onTheme,
  budget,
  budgetWarn = false,
  budgetBlocked = false,
  budgetTitle,
  agentMode = "docked",
  onToggleAgent,
  companion,
  children,
}: Props) {
  const limit = budget?.limit ?? 2;
  const spent = budget?.spent ?? 0;
  const chipTone = budgetBlocked
    ? "border-err bg-err-bg text-err"
    : budgetWarn
      ? "border-warn-line bg-warn-bg text-warn-title font-semibold"
      : "border-line bg-surface-2 text-ink-soft";

  return (
    <div className="flex h-dvh w-screen flex-col overflow-hidden bg-paper text-ink-soft">
      <header className="flex h-15 min-h-[3.75rem] shrink-0 items-center justify-between gap-3 border-b-2 border-line-2 bg-surface px-3 shadow-[var(--shadow-sm)] sm:px-5">
        <div className="flex min-w-0 items-center gap-3 overflow-hidden">
          <div className="flex shrink-0 items-center gap-2.5">
            <div className="flex size-9 shrink-0 items-center justify-center rounded-xl bg-ink">
              <Brand />
            </div>
            <div className="hidden flex-col leading-tight 2xl:flex">
              <span className="sidebar-brand">Trợ lý luật giao thông</span>
              <span className="text-[11px] font-bold uppercase tracking-[0.06em] text-ink-faint">Quản trị</span>
            </div>
          </div>
          <select aria-label="Chọn mục quản trị" value={tab} onChange={e => onTab(e.target.value as AdminTab)}
            className="min-w-0 h-10 rounded-xl border border-line-2 bg-surface px-2.5 text-[14px] font-bold text-ink xl:hidden">
            {ADMIN_TABS.map(([key, label]) => <option key={key} value={key} label={label} />)}
          </select>
          <nav aria-label="Mục quản trị" className="hidden xl:flex min-w-0 items-center gap-1 overflow-x-auto">
            {ADMIN_TABS.map(([key, label, Icon]) => {
              const on = key === tab;
              return (
                <button
                  key={key}
                  type="button"
                  aria-current={on ? "page" : undefined}
                  onClick={() => onTab(key)}
                  className={`pressable flex shrink-0 items-center gap-1.5 rounded-xl border px-3 py-2 text-[13.5px] ${
                    on
                      ? "border-brand-200 bg-brand-50 font-bold text-brand-700 shadow-[var(--shadow-xs)]"
                      : "border-transparent font-medium text-ink-mute hover:bg-surface-2 hover:text-ink"
                  }`}
                >
                  <Icon className={`size-4 ${on ? "text-brand-600" : "text-ink-faint"}`} />
                  <span>{label}</span>
                </button>
              );
            })}
          </nav>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          <span
            aria-label={`Ngân sách Copilot ${spent.toFixed(3)} trên ${limit.toFixed(2)}${budgetWarn ? " — cảnh báo" : ""}${budgetBlocked ? " — đã chạm trần" : ""}`}
            data-warning={budgetWarn ? "true" : "false"}
            data-blocked={budgetBlocked ? "true" : "false"}
            title={budgetTitle ?? "Ngân sách Copilot tháng này (trần cứng $2.00, cảnh báo từ $1.60)"}
            className={`hidden items-center rounded-xl border px-2.5 py-1.5 font-mono text-[12px] font-semibold md:inline-flex ${chipTone}`}
          >
            Copilot ${spent.toFixed(3)} / ${limit.toFixed(2)}
          </span>
          <span className="hidden max-w-[160px] truncate text-[13px] font-medium text-ink-mute lg:inline" title={email}>
            <ShieldCheck className="mr-1 inline size-3.5 text-ink-faint" />{email}
          </span>
          {onToggleAgent && (
            <button
              type="button"
              onClick={onToggleAgent}
              aria-label={agentMode === "docked" ? "Ẩn cột Agent" : "Ghim Agent"}
              title={agentMode === "docked" ? "Ẩn cột AI Copilot" : "Mở AI Copilot"}
              className={`pressable hidden h-9 items-center gap-1.5 rounded-xl border px-3 text-[13px] font-semibold lg:inline-flex ${
                agentMode === "docked"
                  ? "border-brand-200 bg-brand-50 text-brand-700 shadow-[var(--shadow-xs)]"
                  : "border-brand-700 bg-brand-700 text-white hover:bg-brand-600 shadow-[var(--shadow-xs)]"
              }`}
            >
              <Bot className="size-4" />
              <span className="hidden 2xl:inline">AI Copilot</span>
              <span className="sr-only">{agentMode === "docked" ? "Ẩn cột Agent" : "Ghim Agent"}</span>
            </button>
          )}
          <button
            type="button"
            onClick={onTheme}
            aria-label="Chuyển chế độ giao diện"
            title="Chuyển chế độ sáng/tối"
            className="pressable flex size-9 shrink-0 items-center justify-center rounded-xl border-[1.5px] border-line-3 bg-surface text-ink-mute shadow-[var(--shadow-xs)] hover:border-brand-400 hover:text-ink"
          >
            {dark ? <Moon className="size-4" /> : <Sun className="size-4" />}
          </button>
          <button
            type="button"
            onClick={onLogout}
            aria-label="Đăng xuất"
            className="pressable flex h-9 items-center gap-1.5 rounded-xl border-[1.5px] border-line-3 bg-surface px-3 text-[13px] font-semibold text-ink-soft shadow-[var(--shadow-xs)] hover:border-brand-400 hover:text-ink"
          >
            <LogOut className="size-4" /><span className="hidden sm:inline">Đăng xuất</span>
          </button>
        </div>
      </header>

      <div className="flex min-h-0 flex-1 overflow-hidden">
        <main key={tab} className="min-w-0 flex-1 overflow-y-auto overflow-x-hidden px-4 py-5 sm:px-6">
          <div className="mx-auto w-full max-w-6xl pb-24 animate-tab-in">{children ?? <p className="text-[14.5px] text-ink-soft">Chưa có nội dung.</p>}</div>
        </main>
        {companion}
      </div>
    </div>
  );
}
