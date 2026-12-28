import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { ApiError } from "./api";
import {
  budgetExhausted,
  budgetWarning,
  getBudget,
  getCaseDetail,
  isTerminalRunStatus,
  listCases,
  normalizeRun,
  openCaseFromFeedback,
  proposeConfirmWrite,
  resumeRun,
  runGateReason,
  sendCompanionMessage,
  startRun,
  stopRun,
  streamRunEvents,
  type CompanionContext,
  type CompanionReply,
  type CompanionTab,
  type CompanionUiAction,
  type CopilotBudget,
  type CopilotCase,
  type CopilotCaseDetail,
  type CopilotRun,
  type CopilotRunEvent,
  type EngineMode,
  type ProposedConfirmation,
} from "../api/copilot";

export const errorText = (e: unknown, fallback = "Không tải được dữ liệu, hãy thử lại."): string =>
  e instanceof ApiError && e.detail ? e.detail : e instanceof ApiError && e.status ? `HTTP ${e.status}` : fallback;

type StreamState = "idle" | "connecting" | "live" | "reconnecting" | "closed" | "error";

interface CopilotContextValue {
  budget: CopilotBudget | null;
  budgetError: string | null;
  refreshBudget: () => void;
  budgetWarn: boolean;
  budgetBlocked: boolean;
  runGate: string | null;
  cases: CopilotCase[];
  casesError: string | null;
  refreshCases: () => void;
  navigation: CompanionUiAction | null;
  setTabContext: (context: CompanionContext | null) => void;
  approvalTarget: number | null;
  openApproval: (caseId: number | null) => void;
  selectedCaseId: number | null;
  selectCase: (id: number | null) => void;
  caseDetail: CopilotCaseDetail | null;
  detailError: string | null;
  detailLoading: boolean;
  refreshCase: () => void;
  activeRun: CopilotRun | null;
  runEvents: CopilotRunEvent[];
  runError: string | null;
  streamState: StreamState;
  startInvestigation: (caseId: number, engineMode?: EngineMode | null) => Promise<CopilotRun>;
  stopInvestigation: (runId: number) => Promise<void>;
  resumeInvestigation: (runId: number) => Promise<void>;
  openFromFeedback: (kind: string, id: number) => Promise<CopilotCase>;
  sendCompanion: (message: string, uiMode?: "docked" | "float" | "collapsed") => Promise<CompanionReply>;
  confirmWrite: (confirmation: ProposedConfirmation) => Promise<unknown>;
  lawCheckRevision: number;
}

const CopilotContext = createContext<CopilotContextValue | null>(null);

export function useCopilot(): CopilotContextValue {
  const value = useContext(CopilotContext);
  if (!value) throw new Error("useCopilot phải nằm trong CopilotProvider");
  return value;
}

export function CopilotProvider({
  activeTab,
  onTabChange,
  children,
}: {
  activeTab: CompanionTab;
  onTabChange: (tab: string) => void;
  children: ReactNode;
}) {
  const [budget, setBudget] = useState<CopilotBudget | null>(null);
  const [budgetError, setBudgetError] = useState<string | null>(null);
  const [cases, setCases] = useState<CopilotCase[]>([]);
  const [casesError, setCasesError] = useState<string | null>(null);
  const [navigation, setNavigation] = useState<CompanionUiAction | null>(null);
  const [tabContext, setTabContext] = useState<CompanionContext | null>(null);
  const [lawCheckRevision, setLawCheckRevision] = useState(0);
  useEffect(() => {
    if (navigation && navigation.tab !== activeTab) setNavigation(null);
  }, [activeTab, navigation]);
  const [selectedCaseId, setSelectedCaseId] = useState<number | null>(null);
  const [approvalTarget, setApprovalTarget] = useState<number | null>(null);
  const openApproval = useCallback((caseId: number | null) => {
    setApprovalTarget(caseId);
    if (caseId != null) {
      setSelectedCaseId(caseId);
      onTabChange("cases");
    }
  }, [onTabChange]);
  const [caseDetail, setCaseDetail] = useState<CopilotCaseDetail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailTick, setDetailTick] = useState(0);
  const [activeRun, setActiveRun] = useState<CopilotRun | null>(null);
  const [runEvents, setRunEvents] = useState<CopilotRunEvent[]>([]);
  const [runError, setRunError] = useState<string | null>(null);
  const [streamState, setStreamState] = useState<StreamState>("idle");

  const selectedCaseRef = useRef<number | null>(null);
  const streamAbortRef = useRef<AbortController | null>(null);
  const streamRunRef = useRef<number | null>(null);
  const eventSeqsRef = useRef<Set<number>>(new Set());

  useEffect(() => {
    selectedCaseRef.current = selectedCaseId;
  }, [selectedCaseId]);

  const refreshBudget = useCallback(() => {
    getBudget()
      .then((b) => {
        setBudget(b);
        setBudgetError(null);
      })
      .catch((e: unknown) => setBudgetError(errorText(e, "Không tải được ngân sách Copilot.")));
  }, []);

  const refreshCases = useCallback(() => {
    listCases()
      .then((rows) => {
        setCases(rows);
        setCasesError(null);
        setSelectedCaseId((current) => current ?? rows[0]?.id ?? null);
      })
      .catch((e: unknown) => setCasesError(errorText(e, "Không tải được danh sách hồ sơ.")));
  }, []);

  const refreshCase = useCallback(() => setDetailTick((t) => t + 1), []);

  useEffect(() => {
    refreshBudget();
    // Tải ngầm danh sách để biết vụ đang chạy cho Companion; lỗi 401 không đá người dùng
    // khỏi phiên vì các tab nghiệp vụ vẫn có lời gọi riêng kiểm tra phiên.
    listCases({ expireOn401: false })
      .then((rows) => {
        setCases(rows);
        setCasesError(null);
        setSelectedCaseId((current) => current ?? rows[0]?.id ?? null);
      })
      .catch((e: unknown) => setCasesError(errorText(e, "Không tải được danh sách hồ sơ.")));
  }, [refreshBudget]);

  const stopStream = useCallback(() => {
    streamAbortRef.current?.abort();
    streamAbortRef.current = null;
    streamRunRef.current = null;
  }, []);

  useEffect(() => () => stopStream(), [stopStream]);

  const delay = (ms: number, signal: AbortSignal) =>
    new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => {
        signal.removeEventListener("abort", onAbort);
        resolve();
      }, ms);
      const onAbort = () => {
        clearTimeout(timer);
        reject(new DOMException("aborted", "AbortError"));
      };
      if (signal.aborted) {
        clearTimeout(timer);
        reject(new DOMException("aborted", "AbortError"));
        return;
      }
      signal.addEventListener("abort", onAbort, { once: true });
    });

  const applyEvent = useCallback((run: CopilotRun, ev: CopilotRunEvent) => {
    const type = ev.type.toLowerCase();
    const data = ev.data;
    if (type !== "snapshot") {
      if (ev.seq != null) {
        if (eventSeqsRef.current.has(ev.seq)) return;
        eventSeqsRef.current.add(ev.seq);
      }
      setRunEvents((prev) => [...prev, ev]);
    }
    setActiveRun((prev) => {
      if (type === "snapshot") {
        const snap = data.run;
        if (snap && typeof snap === "object" && !Array.isArray(snap)) {
          const parsed = normalizeRun(snap);
          return { ...(prev && prev.id === parsed.id ? prev : run), ...parsed };
        }
        return prev && prev.id === run.id ? prev : run;
      }
      const base = prev && prev.id === run.id ? prev : run;
      const next: CopilotRun = { ...base };
      const status = typeof data.status === "string" ? data.status : null;
      if (type === "draft_ready") next.status = "draft_ready";
      else if (type === "paused") {
        next.status = status ?? (data.reason === "paused_budget" ? "paused_budget" : "paused_restart");
      } else if (type === "error") next.status = status ?? "error";
      else if (type === "done") next.status = status ?? "draft_ready";
      else if (type === "step_started" || type === "tool_called" || type === "step_completed") next.status = "running";
      else if (status) next.status = status;
      const cost = data.cost_usd;
      if (typeof cost === "number" && Number.isFinite(cost)) next.cost_usd = cost;
      const stepSeq = data.step_seq ?? data.step_count;
      if (typeof stepSeq === "number" && Number.isFinite(stepSeq)) {
        next.step_count = Math.max(next.step_count, stepSeq);
      }
      const toolCount = data.tool_call_count ?? data.tool_calls_total;
      if (typeof toolCount === "number" && Number.isFinite(toolCount)) next.tool_call_count = toolCount;
      if (data.last_call_uncertain === true) next.last_call_uncertain = true;
      return next;
    });
  }, []);

  const startStream = useCallback(
    (run: CopilotRun) => {
      if (!run.id) return;
      if (streamRunRef.current === run.id && streamAbortRef.current && !streamAbortRef.current.signal.aborted) {
        return;
      }
      stopStream();
      const controller = new AbortController();
      streamAbortRef.current = controller;
      streamRunRef.current = run.id;
      eventSeqsRef.current = new Set();
      setRunError(null);
      setStreamState("connecting");

      const loop = async () => {
        let lastSeq: number | null = null;
        let finished = false;
        while (!controller.signal.aborted && !finished) {
          try {
            setStreamState(lastSeq == null ? "connecting" : "reconnecting");
            for await (const ev of streamRunEvents(run.id, lastSeq, controller.signal)) {
              if (controller.signal.aborted) return;
              if (ev.seq != null) lastSeq = ev.seq;
              applyEvent(run, ev);
              const type = ev.type.toLowerCase();
              const status = typeof ev.data.status === "string" ? ev.data.status : null;
              if (type === "snapshot") {
                const snapshotRun = ev.data.run;
                const snapshotStatus =
                  snapshotRun && typeof snapshotRun === "object" && !Array.isArray(snapshotRun)
                    ? (snapshotRun as Record<string, unknown>).status
                    : null;
                // Snapshot trạng thái kết thúc: backend replay nốt rồi đóng stream, không nối lại.
                if (typeof snapshotStatus === "string" && isTerminalRunStatus(snapshotStatus)) {
                  finished = true;
                  setStreamState("closed");
                }
                continue;
              }
              if (
                type === "done" ||
                type === "draft_ready" ||
                type === "paused" ||
                type === "error" ||
                (status != null && isTerminalRunStatus(status))
              ) {
                finished = true;
                setStreamState("closed");
                break;
              }
            }
          } catch (e) {
            if (controller.signal.aborted) return;
            const fatal = e instanceof ApiError && e.status >= 400 && e.status < 500;
            setRunError(errorText(e, "Mất kết nối luồng tiến trình điều tra."));
            setStreamState(fatal ? "error" : "reconnecting");
            if (fatal) return;
          }
          if (finished || controller.signal.aborted) break;
          setStreamState("reconnecting");
          try {
            await delay(250, controller.signal);
          } catch {
            return;
          }
        }
      };

      void loop().finally(() => {
        if (controller.signal.aborted) return;
        setStreamState((s) => (s === "error" ? s : "closed"));
        refreshBudget();
        refreshCases();
        if (selectedCaseRef.current != null) refreshCase();
      });
    },
    [applyEvent, refreshBudget, refreshCase, refreshCases, stopStream],
  );

  useEffect(() => {
    if (selectedCaseId == null) {
      setCaseDetail(null);
      setDetailError(null);
      setDetailLoading(false);
      return;
    }
    let live = true;
    setDetailLoading(true);
    setDetailError(null);
    getCaseDetail(selectedCaseId)
      .then((detail) => {
        if (!live) return;
        setCaseDetail(detail);
        const latest = detail.latest_run;
        if (latest) {
          setActiveRun(latest);
          if (latest.status === "running") {
            setRunError(null);
            startStream(latest);
          }
        }
      })
      .catch((e: unknown) => {
        if (live) setDetailError(errorText(e, "Không tải được chi tiết hồ sơ."));
      })
      .finally(() => {
        if (live) setDetailLoading(false);
      });
    return () => {
      live = false;
    };
    // startStream/refs ổn định; chỉ tải lại khi đổi hồ sơ hoặc yêu cầu refresh.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedCaseId, detailTick]);


  const selectCase = useCallback((id: number | null) => {
    setSelectedCaseId(id);
    if (id == null) setCaseDetail(null);
  }, []);

  const startInvestigation = useCallback(
    async (caseId: number, engineMode?: EngineMode | null) => {
      const run = await startRun(caseId, engineMode);
      setRunEvents([]);
      setRunError(null);
      setActiveRun(run);
      startStream(run);
      refreshBudget();
      refreshCases();
      if (selectedCaseRef.current === caseId) refreshCase();
      return run;
    },
    [refreshBudget, refreshCase, refreshCases, startStream],
  );

  const stopInvestigation = useCallback(
    async (runId: number) => {
      const run = await stopRun(runId);
      setActiveRun(run);
      refreshBudget();
      refreshCase();
    },
    [refreshBudget, refreshCase],
  );

  const resumeInvestigation = useCallback(
    async (runId: number) => {
      const run = await resumeRun(runId);
      setRunError(null);
      setActiveRun(run);
      setRunEvents([]);
      stopStream();
      startStream(run);
      refreshBudget();
      refreshCase();
    },
    [refreshBudget, refreshCase, startStream, stopStream],
  );

  const openFromFeedback = useCallback(
    async (kind: string, id: number) => {
      const opened = await openCaseFromFeedback(kind, id);
      setSelectedCaseId(opened.id);
      refreshCases();
      refreshCase();
      onTabChange("cases");
      return opened;
    },
    [onTabChange, refreshCase, refreshCases],
  );

  const applyUiAction = useCallback(
    (reply: CompanionReply) => {
      const action = reply.ui_action;
      if (!action) return;
      const tab = action.tab;
      const caseId = action.case_id ?? null;
      if (tab && ["overview", "cases", "feedback", "traces", "accounts", "cost", "settings"].includes(tab)) {
        setNavigation(action);
        onTabChange(tab);
      }
      if (caseId != null) {
        setSelectedCaseId(caseId);
        if (!tab) onTabChange("cases");
      }
      if (action.run_id != null) {
        const info = reply.run;
        const run: CopilotRun = {
          id: action.run_id,
          case_id: info?.run_id === action.run_id ? info.case_id : caseId ?? selectedCaseRef.current ?? 0,
          engine_mode: info?.engine_mode ?? "",
          status: info?.status ?? "running",
          step_count: 0,
          tool_call_count: 0,
          cost_usd: 0,
          cost_unknown: false,
          last_call_uncertain: false,
          cancel_requested_at: null,
          state: {},
          draft: null,
        };
        setRunEvents([]);
        setRunError(null);
        setActiveRun(run);
        stopStream();
        startStream(run);
        refreshBudget();
        if (selectedCaseRef.current != null) refreshCase();
      }
    },
    [onTabChange, refreshBudget, refreshCase, startStream, stopStream],
  );

  const sendCompanion = useCallback(
    async (message: string, uiMode?: "docked" | "float" | "collapsed") => {
      const id = activeTab === "cases" ? selectedCaseId : null;
      const detail = caseDetail?.case.id === id ? caseDetail : null;
      const context: CompanionContext = {
        active_tab: activeTab,
        case_id: id,
        trace_id: detail?.feedback?.trace_id || null,
        feedback_ref: detail?.case.feedback_kind && detail.case.feedback_id != null
          ? { kind: detail.case.feedback_kind, id: detail.case.feedback_id } : null,
        doc_id: detail?.case.target_doc_id ?? null,
        reason: detail?.feedback?.reason ?? null,
        ...(tabContext?.active_tab === activeTab ? tabContext : {}),
      };
      const reply = await sendCompanionMessage(message, context, uiMode);
      applyUiAction(reply);
      if (reply.cost_usd > 0) refreshBudget();
      return reply;
    },
    [activeTab, applyUiAction, caseDetail, refreshBudget, selectedCaseId, tabContext],
  );

  const confirmWrite = useCallback(
    async (confirmation: ProposedConfirmation) => {
      const result = await proposeConfirmWrite(confirmation);
      if (confirmation.action === "run_law_check" || confirmation.action === "update_law_schedule") {
        setLawCheckRevision((n) => n + 1);
      }
      refreshBudget();
      refreshCases();
      refreshCase();
      return result;
    },
    [refreshBudget, refreshCase, refreshCases],
  );

  const value = useMemo<CopilotContextValue>(
    () => ({
      budget,
      budgetError,
      refreshBudget,
      budgetWarn: budgetWarning(budget),
      budgetBlocked: budgetExhausted(budget),
      runGate: runGateReason(budget, budgetError),
      cases,
      casesError,
      refreshCases,
      navigation,
      setTabContext,
      approvalTarget,
      openApproval,
      selectedCaseId,
      selectCase,
      caseDetail,
      detailError,
      detailLoading,
      refreshCase,
      activeRun,
      runEvents,
      runError,
      streamState,
      startInvestigation,
      stopInvestigation,
      resumeInvestigation,
      openFromFeedback,
      sendCompanion,
      confirmWrite,
      lawCheckRevision,
    }),
    [
      activeRun,
      budget,
      budgetError,
      caseDetail,
      cases,
      casesError,
      confirmWrite,
      lawCheckRevision,
      detailError,
      detailLoading,
      openFromFeedback,
      refreshBudget,
      refreshCase,
      refreshCases,
      resumeInvestigation,
      runError,
      runEvents,
      selectCase,
      approvalTarget,
      navigation,
      openApproval,
      selectedCaseId,
      sendCompanion,
      startInvestigation,
      stopInvestigation,
      streamState,
    ],
  );

  return <CopilotContext.Provider value={value}>{children}</CopilotContext.Provider>;
}
