import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  Bot,
  PanelRight,
  PanelRightClose,
  Play,
  Send,
  ShieldCheck,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { latestValue } from "../lib/run-events";
import { errorText, useCopilot } from "../lib/copilot-controller";
import type { CompanionTab, ProposedConfirmation } from "../api/copilot";
import { usd } from "../lib/format";
import {
  COPILOT_DEFAULT_WIDTH,
  COPILOT_MAX_WIDTH,
  COPILOT_MIN_WIDTH,
  clampCopilotWidth,
  readCopilotDraft,
  readCopilotMessages,
  readCopilotWidth,
  saveCopilotDraft,
  saveCopilotMessages,
  saveCopilotWidth,
} from "../lib/persistence";
import { MarkdownText } from "./MarkdownText";

export type AgentMode = "docked" | "float" | "collapsed";

const TAB_LABEL: Record<CompanionTab, string> = {
  overview: "Tổng quan",
  cases: "Kiểm tra luật",
  feedback: "Phản hồi",
  traces: "Trace",
  accounts: "Tài khoản",
  cost: "Chi phí",
  settings: "Cấu hình",
};

interface UiConfirmation extends ProposedConfirmation {
  confirmed?: boolean;
  error?: string | null;
}

interface AgentMessage {
  id: string;
  role: "user" | "agent";
  text: string;
  time: string;
  confirmations?: UiConfirmation[];
  cost_usd?: number;
  privacyBlocked?: boolean;
}

const nowTime = () => new Date().toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" });

const LAW_STATUS_LABEL: Record<string, string> = {
  up_to_date: "Còn hiệu lực",
  outdated: "Có sửa đổi",
  repealed: "Hết hiệu lực",
  unverified: "Chưa xác minh",
  error: "Lỗi",
  running: "Đang kiểm tra",
};

function formatConfirmationOutcome(confirmation: ProposedConfirmation, raw: unknown): string | null {
  const obj = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : null;
  if (confirmation.action === "run_law_check" && obj) {
    const res = obj.result && typeof obj.result === "object" ? (obj.result as Record<string, unknown>) : null;
    if (res) {
      const docId = typeof res.doc_id === "string" ? res.doc_id : "";
      const prov = typeof res.provision_ref === "string" && res.provision_ref ? ` · ${res.provision_ref}` : "";
      const statusKey = typeof res.status === "string" ? res.status : "unverified";
      const statusLabel = LAW_STATUS_LABEL[statusKey] ?? statusKey;
      const cost = typeof res.cost_usd === "number" ? usd(res.cost_usd) : null;
      const summary = typeof res.summary === "string" ? res.summary.trim() : "";
      const lines: string[] = [
        `### Kết quả kiểm tra ${docId}${prov}`,
        `- Trạng thái: **${statusLabel}**${cost ? ` · Chi phí: \`${cost}\`` : ""}`,
      ];
      if (summary) lines.push("", summary);
      const amending = Array.isArray(res.amending_docs) ? res.amending_docs : [];
      if (amending.length > 0) {
        lines.push("", "**Văn bản sửa đổi / bổ sung phát hiện**");
        for (const item of amending) {
          if (!item || typeof item !== "object") continue;
          const a = item as Record<string, unknown>;
          const num = typeof a.doc_number === "string" ? a.doc_number : "";
          const title = typeof a.title === "string" && a.title ? ` — ${a.title}` : "";
          const eff = typeof a.effective_on === "string" && a.effective_on ? ` (hiệu lực ${a.effective_on})` : "";
          const note = typeof a.note === "string" && a.note ? `: ${a.note}` : "";
          const link = typeof a.url === "string" && a.url ? ` ([Nguồn](${a.url}))` : "";
          lines.push(`- **${num}**${title}${eff}${note}${link}`);
        }
      }
      const sources = Array.isArray(res.sources) ? res.sources : [];
      if (sources.length > 0) {
        lines.push("", "**Nguồn đối chiếu**");
        for (const s of sources.slice(0, 4)) {
          if (!s || typeof s !== "object") continue;
          const src = s as Record<string, unknown>;
          const url = typeof src.url === "string" ? src.url : "";
          const title = typeof src.title === "string" && src.title ? src.title : url;
          if (url) lines.push(`- [${title}](${url})`);
        }
      }
      return lines.join("\n");
    }
    const job = obj.active_job && typeof obj.active_job === "object" ? (obj.active_job as Record<string, unknown>) : null;
    if (job) {
      const completed = typeof job.completed === "number" ? job.completed : 0;
      const total = typeof job.total === "number" ? job.total : 0;
      return `Đã khởi chạy kiểm tra toàn bộ văn bản (**${completed}/${total}**). Bạn có thể theo dõi tiến trình trực tiếp ở tab **Kiểm tra luật**.`;
    }
  }
  if (confirmation.action === "update_law_schedule" && obj && typeof obj.enabled === "boolean") {
    const days = typeof obj.interval_days === "number" ? obj.interval_days : 30;
    return `Đã cập nhật lịch kiểm tra định kỳ **${days} ngày**: **${obj.enabled ? "Bật" : "Tắt"}**.`;
  }
  return null;
}

export function AgentCompanion({
  mode,
  onModeChange,
  activeTab,
}: {
  mode: AgentMode;
  onModeChange: (mode: AgentMode) => void;
  activeTab: CompanionTab;
}) {
  const {
    sendCompanion,
    confirmWrite,
    openApproval,
    activeRun,
    runEvents,
    runError,
    stopInvestigation,
    resumeInvestigation,
    selectedCaseId,
    caseDetail,
    budget,
    runGate,
  } = useCopilot();
  const [messages, setMessages] = useState<AgentMessage[]>(() => readCopilotMessages<AgentMessage>());
  const [input, setInput] = useState(readCopilotDraft);
  const [busy, setBusy] = useState(false);
  const [confirmBusy, setConfirmBusy] = useState<string | null>(null);
  const [width, setWidth] = useState(readCopilotWidth);
  const [resizing, setResizing] = useState(false);
  const seqRef = useRef(
    messages.reduce((max, m) => {
      const n = Number(m.id.replace(/^m-/, ""));
      return Number.isFinite(n) && n > max ? n : max;
    }, 1),
  );
  useEffect(() => { saveCopilotMessages(messages); }, [messages]);
  useEffect(() => { saveCopilotDraft(input); }, [input]);
  useEffect(() => { saveCopilotWidth(width); }, [width]);

  const startResize = (startX: number) => {
    const originWidth = width;
    setResizing(true);
    const prevCursor = document.body.style.cursor;
    const prevSelect = document.body.style.userSelect;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";

    const onMove = (ev: PointerEvent) => {
      const delta = startX - ev.clientX;
      setWidth(clampCopilotWidth(originWidth + delta));
    };
    const onUp = () => {
      setResizing(false);
      document.body.style.cursor = prevCursor;
      document.body.style.userSelect = prevSelect;
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  };
  const nextId = () => {
    seqRef.current += 1;
    return `m-${seqRef.current}`;
  };

  const running = activeRun && activeRun.status === "running" ? activeRun : null;
  const paused = activeRun && activeRun.status === "paused_restart" ? activeRun : null;
  const runBusy = busy || confirmBusy !== null;
  const [runActionError, setRunActionError] = useState<string | null>(null);
  const currentNode = latestValue(runEvents, ["node_name", "node"]);
  const currentTool = latestValue(runEvents, ["tool_name"]);
  const currentSource = latestValue(runEvents, ["url", "final_url"]);
  const currentError = latestValue(runEvents, ["reason", "error_type", "error_code", "code", "message"]);
  const currentResult = latestValue(runEvents, ["verdict", "status", "summary"]);
  const runAction = async (fn: () => Promise<void>, fallback: string) => {
    setRunActionError(null);
    try {
      await fn();
    } catch (e) {
      setRunActionError(errorText(e, fallback));
    }
  };
  const subtitle = running
    ? `Đang chạy #${running.case_id}`
    : TAB_LABEL[activeTab];

  const send = async (raw: string) => {
    const text = raw.trim();
    if (!text || busy) return;
    const userMsg: AgentMessage = { id: nextId(), role: "user", text, time: nowTime() };
    setMessages((prev) => [...prev, userMsg]);
    setInput("");
    setBusy(true);
    try {
      const reply = await sendCompanion(text, mode);
      setMessages((prev) => [
        ...prev,
        {
          id: nextId(),
          role: "agent",
          text: reply.reply || (reply.privacy_blocked
            ? "PrivacyGuard đã chặn gửi nội dung ra ngoài. Hãy che thông tin cá nhân trước khi gửi lại."
            : "Không có phản hồi nội dung."),
          time: nowTime(),
          confirmations: reply.proposed_confirmations.map((c) => ({ ...c })),
          cost_usd: reply.cost_usd,
          privacyBlocked: reply.privacy_blocked,
        },
      ]);
    } catch (e) {
      setMessages((prev) => [
        ...prev,
        { id: nextId(), role: "agent", text: errorText(e, "Không gửi được yêu cầu cho AI Agent."), time: nowTime() },
      ]);
    } finally {
      setBusy(false);
    }
  };

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    void send(input);
  };

  const confirm = async (messageId: string, index: number) => {
    let target: UiConfirmation | null = null;
    setMessages((prev) =>
      prev.map((m) => {
        if (m.id !== messageId || !m.confirmations) return m;
        const copy = [...m.confirmations];
        const item = copy[index];
        if (item) target = item;
        return m;
      }),
    );
    // Lấy trực tiếp từ state hiện tại (cập nhật đồng bộ bên dưới cũng dùng closure).
    const message = messages.find((m) => m.id === messageId);
    const confirmation = target ?? message?.confirmations?.[index];
    if (!confirmation) return;
    const key = `${messageId}:${index}`;
    setConfirmBusy(key);
    try {
      const outcome = await confirmWrite(confirmation);
      const summaryReply = formatConfirmationOutcome(confirmation, outcome);
      setMessages((prev) => {
        const updated = prev.map((m) =>
          m.id === messageId && m.confirmations
            ? {
                ...m,
                confirmations: m.confirmations.map((c, i) =>
                  i === index ? { ...c, confirmed: true, error: null } : c,
                ),
              }
            : m,
        );
        if (!summaryReply) return updated;
        return [...updated, { id: nextId(), role: "agent", text: summaryReply, time: nowTime() }];
      });
    } catch (e) {
      const detail = errorText(e, "Không thực hiện được thao tác xác nhận.");
      setMessages((prev) =>
        prev.map((m) =>
          m.id === messageId && m.confirmations
            ? {
                ...m,
                confirmations: m.confirmations.map((c, i) =>
                  i === index ? { ...c, error: detail } : c,
                ),
              }
            : m,
        ),
      );
    } finally {
      setConfirmBusy(null);
    }
  };

  const panel = (
    <div className="flex h-full flex-col overflow-y-auto bg-surface text-ink-soft">
      <header className="flex items-center justify-between gap-2 border-b border-line bg-surface px-4 py-3.5">
        <div className="flex min-w-0 items-center gap-2.5">
          <div className="relative flex size-9 shrink-0 items-center justify-center rounded-xl border border-brand-200 bg-brand-50 text-brand-700">
            <Bot className="size-4.5" />
            <span className={`absolute -bottom-0.5 -right-0.5 size-2.5 rounded-full border-2 border-surface ${busy || running ? "bg-brand-500 animate-pulse" : paused ? "bg-warn-title" : "bg-ok"}`} />
          </div>
          <div className="min-w-0">
            <div className="truncate text-[15px] font-bold leading-tight text-ink">AI Copilot Quản trị</div>
            <div className="truncate text-[12px] font-medium text-ink-mute">{subtitle}</div>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {messages.length > 0 && (
            <button
              type="button"
              aria-label="Xoá hội thoại AI Agent"
              title="Xoá hội thoại hiện tại"
              onClick={() => setMessages([])}
              className="pressable flex size-8 items-center justify-center rounded-lg text-ink-mute hover:bg-surface-2 hover:text-err"
            >
              <Trash2 className="size-4" />
            </button>
          )}
          <button
            type="button"
            aria-label={mode === "docked" ? "Chuyển thành bóng bóng nổi" : "Ghim cạnh phải"}
            title={mode === "docked" ? "Chuyển thành bóng bóng nổi" : "Ghim cạnh phải làm việc song song"}
            onClick={() => onModeChange(mode === "docked" ? "float" : "docked")}
            className="pressable hidden size-8 items-center justify-center rounded-lg text-ink-mute hover:bg-surface-2 hover:text-ink lg:flex"
          >
            {mode === "docked" ? <PanelRightClose className="size-4" /> : <PanelRight className="size-4" />}
          </button>
          <button
            type="button"
            aria-label="Thu gọn AI Agent"
            title="Thu gọn thành bóng bóng"
            onClick={() => onModeChange("collapsed")}
            className="pressable flex size-8 items-center justify-center rounded-lg text-ink-mute hover:bg-surface-2 hover:text-ink"
          >
            <X className="size-4" />
          </button>
        </div>
      </header>

      <div className="flex flex-wrap gap-1.5 border-b border-line bg-paper px-3 py-2.5">
        <button type="button"
          onClick={() => void send("Tóm tắt tình hình hệ thống 7 ngày qua")}
          className="pressable shrink-0 rounded-full border border-line-2 bg-surface px-3 py-1 text-[12.5px] font-semibold text-ink-soft hover:border-brand-400 hover:bg-brand-50 hover:text-brand-700">
          Tóm tắt 7 ngày
        </button>
        <button type="button"
          onClick={() => void send("Có văn bản luật nào đang bị outdated cần cập nhật không?")}
          className="pressable shrink-0 rounded-full border border-line-2 bg-surface px-3 py-1 text-[12.5px] font-semibold text-ink-soft hover:border-brand-400 hover:bg-brand-50 hover:text-brand-700">
          Văn bản outdated
        </button>
        <button type="button"
          onClick={() => void send("Kiểm tra trace lỗi")}
          className="pressable shrink-0 rounded-full border border-line-2 bg-surface px-3 py-1 text-[12.5px] font-semibold text-ink-soft hover:border-brand-400 hover:bg-brand-50 hover:text-brand-700">
          Lọc trace lỗi
        </button>
      </div>

      {budget && (
        <div className={`border-b border-line px-3 py-1.5 text-[11.5px] ${
          runGate ? "bg-warn-bg text-warn-title" : "bg-surface text-ink-mute"
        }`}>
          {running ? `Đang điều tra #${running.case_id} · ${usd(running.cost_usd)}` : paused ? `Tạm dừng #${paused.case_id} · Chọn Tiếp tục để chạy lại` : "Sẵn sàng"}
          {activeTab === "cases" && caseDetail?.case.id === selectedCaseId && caseDetail?.case.feedback_kind ? ` · ngữ cảnh công khai: ${caseDetail.case.feedback_kind}` : ""}
        </div>
      )}

      {(running || paused) && activeRun && (
        <section aria-label="Tiến trình điều tra của Agent" className="space-y-1.5 border-b border-line bg-brand-50 px-3 py-2 text-[12px]">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-ink">
              Run #{activeRun.id} · {running ? "đang điều tra" : "tạm dừng sau khởi động lại"} · {usd(activeRun.cost_usd)}
            </span>
            {running ? (
              <button type="button" disabled={runBusy}
                onClick={() => void runAction(() => stopInvestigation(activeRun.id), "Không dừng được điều tra.")}
                className="inline-flex h-7 items-center gap-1 rounded-lg border border-err bg-err-bg px-2 text-[12px] font-semibold text-err disabled:opacity-50">
                <Square className="size-3" /> Dừng
              </button>
            ) : (
              <button type="button" disabled={runBusy || !!runGate}
                onClick={() => void runAction(() => resumeInvestigation(activeRun.id), "Không tiếp tục được điều tra.")}
                className="inline-flex h-7 items-center gap-1 rounded-lg border border-brand-700 bg-brand-700 px-2 text-[12px] font-semibold text-white disabled:opacity-50">
                <Play className="size-3" /> Tiếp tục
              </button>
            )}
          </div>
          {paused && (
            <p className="flex items-start gap-1.5 text-warn-title">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
              <span>Backend/PC khởi động lại — không tự gọi dịch vụ ngoài; chỉ chạy tiếp khi Admin bấm Tiếp tục.{runGate ? ` ${runGate}` : ""}</span>
            </p>
          )}
          <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-ink-mute">
            {currentNode && <span>Bước: {currentNode}</span>}
            {currentTool && <span>Công cụ: <code className="code">{currentTool}</code></span>}
            {currentSource && <span className="break-all">Nguồn: {currentSource}</span>}
            {currentResult && <span>Kết quả: {currentResult}</span>}
            {currentError && <span className="font-semibold text-err">Lỗi: {currentError}</span>}
            {activeRun.last_call_uncertain && <span className="font-semibold text-warn-title">Lượt gọi dở lúc tắt máy được giữ bảo thủ 100% đặt giữ.</span>}
          </div>
          {runError && <p role="alert" className="font-semibold text-err">{runError}</p>}
          {runActionError && <p role="alert" className="font-semibold text-err">{runActionError}</p>}
        </section>
      )}

      <div role="log" aria-label="Hội thoại AI Agent" className="min-h-32 flex-1 space-y-3.5 overflow-y-auto bg-paper p-3.5">
        {messages.map((m) => (
          <div key={m.id} className={`flex flex-col animate-card-in ${m.role === "user" ? "items-end" : "items-start"}`}>
            <div className={`max-w-[92%] rounded-2xl px-3.5 py-2.5 text-[14px] leading-relaxed ${
              m.role === "user"
                ? "rounded-br-sm border-[1.5px] border-brand-200 bg-brand-100 font-medium text-ink shadow-[var(--shadow-xs)]"
                : m.privacyBlocked
                  ? "rounded-bl-sm border border-warn-line bg-warn-bg text-warn-title shadow-[var(--shadow-xs)]"
                  : "rounded-bl-sm border border-line-2 bg-surface text-ink-body shadow-[var(--shadow-xs)]"
            }`}>
              {m.role === "agent" ? (
                <MarkdownText text={m.text} />
              ) : (
                <p className="whitespace-pre-wrap">{m.text}</p>
              )}
              {m.privacyBlocked && (
                <p className="mt-1 text-[12px] font-semibold">PrivacyGuard đã chặn dữ liệu nhạy cảm.</p>
              )}
              {m.confirmations && m.confirmations.length > 0 && (
                <div className="mt-2.5 space-y-2 border-t border-line pt-2.5">
                  {m.confirmations.map((c, i) => (
                    <div key={i} role="group" aria-label="Thẻ xác nhận thao tác"
                      className="animate-card-in rounded-xl border-[1.5px] border-brand-200 border-l-4 border-l-brand-600 bg-brand-50/90 p-3 text-[13px] text-ink-body shadow-[var(--shadow-xs)]">
                      <div className="flex items-start gap-2.5">
                        <ShieldCheck className="mt-0.5 size-4.5 shrink-0 text-brand-700" />
                        <div className="min-w-0 flex-1 space-y-1.5">
                          <p className="font-bold text-ink">{c.description || c.title || "Thao tác cần Admin xác nhận"}</p>
                          {c.impact && <p className="text-ink-soft">{c.impact}</p>}
                          {c.endpoint && <p className="break-all font-mono text-[11.5px] text-ink-mute">{c.method ?? "POST"} {c.endpoint}</p>}
                          {c.missing_context && c.missing_context.length > 0 && (
                            <p className="text-[12px] font-semibold text-warn-title">
                              Thiếu ngữ cảnh công khai: {c.missing_context.join(", ")} — mở đúng hồ sơ/phản hồi rồi thử lại.
                            </p>
                          )}
                          {!c.confirmed && <p className="text-[12px] text-ink-mute">Chưa gọi API ghi — bấm xác nhận để thực thi.</p>}
                          {c.action === "approve_case" || c.action === "approve_amendment" ? (
                            <button type="button" disabled={c.case_id == null}
                              className="pressable font-semibold text-brand-700 hover:underline disabled:opacity-50"
                              onClick={() => { if (c.case_id != null) openApproval(c.case_id); }}>
                              Mở biểu mẫu duyệt
                            </button>
                          ) : c.confirmed ? (
                            <p role="status" className="inline-flex items-center gap-1.5 rounded-full border border-ok-line bg-ok-bg px-2.5 py-0.5 text-[12.5px] font-semibold text-ok">
                              <CheckIcon /> Đã xác nhận và gửi yêu cầu.
                            </p>
                          ) : (
                            <button type="button" className="pressable mt-1 inline-flex h-9 items-center justify-center gap-1.5 rounded-xl bg-brand-700 px-3.5 text-[13px] font-bold text-white shadow-[var(--shadow-xs)] hover:bg-brand-600 disabled:opacity-50"
                              disabled={confirmBusy === `${m.id}:${i}` || (c.missing_context?.length ?? 0) > 0}
                              onClick={() => void confirm(m.id, i)}>
                              <CheckIcon /> {confirmBusy === `${m.id}:${i}` ? "Đang chạy…" : "Xác nhận"}
                            </button>
                          )}
                          {c.error && <p role="alert" className="text-[12.5px] font-semibold text-err">{c.error}</p>}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
            <span className="mt-1 px-1 text-[11px] text-ink-faint">{m.time}</span>
          </div>
        ))}
        {busy && (
          <div className="inline-flex items-center gap-2 rounded-full border border-brand-200 bg-brand-50 px-3 py-1 text-[13px] font-medium text-brand-700">
            <span className="size-2 rounded-full bg-brand-500 animate-pulse" /> AI Agent đang xử lý…
          </div>
        )}
      </div>

      <form onSubmit={onSubmit} className="border-t border-line bg-surface p-3">
        <div className="flex items-center gap-2 rounded-xl border-[1.5px] border-line-3 bg-paper px-3.5 py-2 transition-[border-color,box-shadow] duration-200 focus-within:border-brand-500 focus-within:ring-2 focus-within:ring-[var(--ai-ring)]">
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="Nhập yêu cầu cho AI Agent..."
            aria-label="Yêu cầu cho AI Agent"
            className="min-w-0 flex-1 bg-transparent text-[14px] text-ink outline-none"
          />
          <button type="submit" aria-label="Gửi yêu cầu" disabled={busy || !input.trim()}
            className="pressable flex size-8 shrink-0 items-center justify-center rounded-lg bg-brand-700 text-white hover:bg-brand-600 disabled:opacity-50">
            <Send className="size-3.5" />
          </button>
        </div>
      </form>
    </div>
  );

  if (mode === "docked") {
    return (
      <aside
        aria-label="AI Agent Quản trị"
        style={{ width: `${width}px` }}
        className="animate-panel-in relative hidden shrink-0 border-l-2 border-line-2 bg-surface lg:block"
      >
        <div
          role="separator"
          tabIndex={0}
          aria-orientation="vertical"
          aria-label="Thay đổi độ rộng cột AI Copilot"
          aria-valuemin={COPILOT_MIN_WIDTH}
          aria-valuemax={COPILOT_MAX_WIDTH}
          aria-valuenow={width}
          title="Kéo để thay đổi độ rộng · Nháy đúp để đặt lại"
          onPointerDown={(e) => { e.preventDefault(); startResize(e.clientX); }}
          onDoubleClick={() => setWidth(COPILOT_DEFAULT_WIDTH)}
          onKeyDown={(e) => {
            if (e.key === "ArrowLeft") { e.preventDefault(); setWidth((w) => clampCopilotWidth(w + 24)); }
            else if (e.key === "ArrowRight") { e.preventDefault(); setWidth((w) => clampCopilotWidth(w - 24)); }
          }}
          className={`group absolute inset-y-0 -left-1.5 z-20 w-3 cursor-col-resize flex items-center justify-center touch-none focus-visible:outline-none ${resizing ? "bg-brand-400/20" : ""}`}
        >
          <span className={`h-10 w-1 rounded-full transition-colors duration-150 ${resizing ? "bg-brand-500" : "bg-transparent group-hover:bg-brand-400 group-focus-visible:bg-brand-500"}`} />
        </div>
        {panel}
      </aside>
    );
  }

  return (
    <div className="fixed bottom-4 right-4 z-40 flex flex-col items-end gap-3"
      onKeyDown={e => { if (e.key === "Escape" && mode === "float") onModeChange("collapsed"); }}>
      {mode === "float" && (
        <section aria-label="Cửa sổ AI Agent nổi"
          className="animate-slide-up fixed inset-0 h-dvh w-screen overflow-hidden bg-surface shadow-[var(--shadow-md)] lg:static lg:h-[min(520px,calc(100dvh-6rem))] lg:w-[400px] lg:rounded-2xl lg:border lg:border-line-2">
          {panel}
        </section>
      )}
      <button
        type="button"
        aria-label={mode === "collapsed" ? "Mở AI Agent" : "Thu gọn Agent"}
        onClick={() => onModeChange(mode === "float" ? "collapsed" : "float")}
        title={mode === "collapsed" ? "Mở AI Agent" : "Thu gọn Agent"}
        className={`relative size-12 items-center justify-center rounded-full bg-brand-700 text-white shadow-md hover:bg-brand-600 ${mode === "float" ? "hidden lg:flex" : "flex"}`}
      >
        <span className={`absolute top-0 right-0 size-3 rounded-full border-2 border-surface ${running || paused ? "bg-[#FCD34D]" : "bg-[#4ADE80]"}`} />
        <Bot className="size-6" />
        <span className="sr-only" role="status">
          {running
            ? `Agent đang chạy #${running.case_id}`
            : paused
              ? `Agent tạm dừng #${paused.case_id}`
              : mode === "float" ? "Thu gọn Agent" : "AI Agent · Sẵn sàng"}
        </span>
      </button>
    </div>
  );
}

function CheckIcon() {
  return (
    <svg aria-hidden viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="size-3.5">
      <path d="M20 6 9 17l-5-5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
