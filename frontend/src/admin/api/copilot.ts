// Client hợp đồng `/api/admin/copilot/*` cho Web Admin. Endpoint JSON dùng `call` chung của
// admin (tự gắn X-Requested-With + xử lý 401); SSE/CSV dùng `fetch` trực tiếp để chủ động
// header `Last-Event-ID` và nhận Blob, vẫn khớp bộ quét test_api_contract.
import { ApiError, call, reportUnauthorized } from "../lib/api";

export type EngineMode = "workflow" | "agent";
export type EnginePolicyStatus = "pending" | "accepted" | "manual_only";
export type RunStatus =
  | "running"
  | "draft_ready"
  | "unverified"
  | "stopped"
  | "paused_restart"
  | "paused_budget"
  | "error";
export type ScopeLevel = "document" | "article" | "clause" | "point" | "annex";
export type EvidenceEffect = "unchanged" | "amended" | "repealed" | "replaced" | "suspended";

export interface EnginePolicy {
  status: EnginePolicyStatus;
  allowed_engines: EngineMode[];
  default_engine: EngineMode | null;
}

export interface CopilotBudget {
  month: string;
  limit: number;
  warning: number;
  spent: number;
  reserved: number;
  remaining: number;
  warning_active: boolean;
  engine_policy: EnginePolicy;
}

export interface EvidenceFactInput {
  target_doc_id: string;
  target_scope_level: ScopeLevel;
  target_provision_ref?: string | null;
  locator: string;
  effect: EvidenceEffect;
  effective_on?: string | null;
  history_through?: string | null;
}

export interface EvidenceFact extends EvidenceFactInput {
  origin?: string;
  confirmed_by_account_id?: number | null;
  confirmed_at?: string | null;
}

export interface CopilotEvidence {
  id: number;
  case_id: number;
  run_id: number | null;
  source_origin: string;
  evidence_kind: string;
  facts: EvidenceFact[];
  url: string | null;
  final_url: string | null;
  accessed_at: string | null;
  http_status: number | null;
  content_type: string | null;
  sha256: string | null;
  byte_length: number | null;
  storage_relpath: string | null;
  excerpt_text: string | null;
  pinned_for_approval: boolean;
}

export interface CopilotExcerpt {
  id: number;
  case_id: number;
  source_field: string;
  redacted_text: string;
  approved_by_account_id: number;
  approved_at: string;
  revoked_at: string | null;
}

export interface DraftClaim {
  statement: string;
  evidence_ids: number[];
  locator: string;
}

export interface DraftDecision {
  verdict: string;
  check_as_of_date: string;
  summary: string;
  proposed_action: string;
  claims: DraftClaim[];
  missing_items: string[];
  policy_violations: string[];
}

export interface ConflictResolution {
  conflicting_evidence_ids: number[];
  resolving_evidence_ids: number[];
  reason: string;
}

export interface CopilotApproval {
  id: number;
  case_id: number;
  run_id: number | null;
  approval_mode: "manual" | "ai_assisted";
  supersedes_approval_id: number | null;
  approved_by_account_id: number | null;
  decision: DraftDecision;
  conflict_resolutions: ConflictResolution[];
  evidence_ids: number[];
  approved_at: string | null;
}

export interface CopilotRun {
  id: number;
  case_id: number;
  engine_mode: EngineMode | string;
  status: RunStatus | string;
  step_count: number;
  tool_call_count: number;
  cost_usd: number;
  cost_unknown: boolean;
  last_call_uncertain: boolean;
  cancel_requested_at: string | null;
  state: Record<string, unknown>;
  draft: DraftDecision | null;
}

export interface FeedbackRef {
  kind: "rating" | "citation";
  id: number;
  trace_id: number;
  trace_status: string | null;
  intent: string | null;
  address: string | null;
  note: string | null;
  rating: number | null;
  chunk_id: string | null;
  reason: string | null;
  created_at: string | null;
}

export interface CopilotFeedbackResolution {
  feedback_kind: "rating" | "citation";
  feedback_id: number;
  resolved_by_account_id: number | null;
  resolved_at: string | null;
  resolution_note: string | null;
  linked_case_id: number | null;
}

export interface CopilotCase {
  id: number;
  source_kind: "schedule" | "feedback";
  schedule_key: string | null;
  feedback_kind: "rating" | "citation" | null;
  feedback_id: number | null;
  target_doc_id: string | null;
  target_scope_level: ScopeLevel | null;
  target_provision_ref: string | null;
  check_as_of_date: string | null;
  status: string;
  due_at: string | null;
  closed_at: string | null;
  closed_by_account_id: number | null;
  created_at: string | null;
}

export interface CopilotCaseDetail {
  case: CopilotCase;
  feedback: FeedbackRef | null;
  evidences: CopilotEvidence[];
  excerpts: CopilotExcerpt[];
  approvals: CopilotApproval[];
  feedback_resolution: CopilotFeedbackResolution | null;
  latest_run: CopilotRun | null;
}

export interface EvidenceInput {
  evidence_kind: string;
  url: string;
  accessed_at: string;
  excerpt_text?: string;
  facts: EvidenceFactInput[];
  file?: File | null;
}

export interface ApprovalInput {
  approval_mode: "manual" | "ai_assisted";
  run_id?: number | null;
  agent_draft_snapshot?: DraftDecision | null;
  supersedes_approval_id?: number | null;
  decision: DraftDecision;
  conflict_resolutions: ConflictResolution[];
}

export interface CopilotRunEvent {
  seq: number | null;
  type: string;
  data: Record<string, unknown>;
}

export type CompanionTab =
  | "overview"
  | "cases"
  | "feedback"
  | "traces"
  | "accounts"
  | "cost"
  | "settings";

export interface CompanionContext {
  active_tab: CompanionTab;
  case_id?: number | null;
  trace_id?: number | null;
  feedback_ref?: { kind: "rating" | "citation"; id: number } | null;
  doc_id?: string | null;
  reason?: string | null;
}

export interface ProposedConfirmation {
  action: string;
  kind: string;
  title: string;
  description: string;
  impact: string;
  method: string;
  endpoint: string | null;
  body: Record<string, unknown>;
  payload: Record<string, unknown>;
  case_id: number | null;
  feedback_kind: string | null;
  feedback_id: number | null;
  account_id: number | null;
  missing_context: string[];
}

export interface CompanionUiAction {
  type: string;
  action: string;
  tab: string | null;
  case_id: number | null;
  run_id: number | null;
  feedback_kind: string | null;
  feedback_id: number | null;
  filter: Record<string, boolean> | null;
}

export interface CompanionRunInfo {
  case_id: number;
  run_id: number | null;
  status: string | null;
  engine_mode: string | null;
}

export interface CompanionBudget {
  month: string;
  spent_usd: number;
  reserved_usd: number;
  limit_usd: number;
  warning_usd: number;
  remaining_usd: number;
  warning_active: boolean;
}

export interface CompanionReply {
  kind: string;
  reply: string;
  llm_used: boolean;
  cost_usd: number;
  privacy_blocked: boolean;
  ui_action: CompanionUiAction | null;
  proposed_confirmations: ProposedConfirmation[];
  run: CompanionRunInfo | null;
  budget: CompanionBudget | null;
}

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const num = (v: unknown, fallback = 0): number => {
  const n = typeof v === "number" ? v : typeof v === "string" && v.trim() !== "" ? Number(v) : Number.NaN;
  return Number.isFinite(n) ? n : fallback;
};
const str = (v: unknown): string | null => (typeof v === "string" ? v : null);
const numOrNull = (v: unknown): number | null => {
  if (v == null || v === "") return null;
  const n = typeof v === "number" ? v : Number(v);
  return Number.isFinite(n) ? n : null;
};
const bool = (v: unknown): boolean => v === true;
const arr = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const idList = (v: unknown): number[] => arr(v).map((x) => num(x, Number.NaN)).filter((n) => Number.isFinite(n));

function normalizePolicy(raw: unknown): EnginePolicy {
  const o = isObj(raw) ? raw : {};
  const allowed = arr(o.allowed_engines).filter((x): x is EngineMode => x === "workflow" || x === "agent");
  const rawStatus = str(o.status);
  const status: EnginePolicyStatus =
    rawStatus === "accepted" || rawStatus === "manual_only" || rawStatus === "pending" ? rawStatus : "pending";
  const defaultRaw = o.default_engine;
  const defaultEngine =
    status === "accepted" && allowed.includes(defaultRaw as EngineMode) ? (defaultRaw as EngineMode) : null;
  return {
    status,
    allowed_engines: status === "accepted" ? allowed : [],
    default_engine: defaultEngine,
  };
}

export function enginePolicyReason(policy: EnginePolicy | null | undefined): string | null {
  if (!policy) return "Chưa tải được chính sách quyền chạy điều tra từ ngân sách.";
  if (policy.status === "pending") {
    return "Chưa có báo cáo nghiệm thu hợp lệ cho hai nhánh điều tra — chỉ xử lý thủ công.";
  }
  if (policy.status === "manual_only") {
    return "Cả hai nhánh điều tra chưa đạt chuẩn nghiệm thu — chỉ xử lý thủ công.";
  }
  if (policy.allowed_engines.length === 0) {
    return "Không có nhánh điều tra nào được phép chạy.";
  }
  if (!policy.default_engine) {
    return "Chính sách chưa chỉ định nhánh điều tra mặc định.";
  }
  return null;
}

export function budgetCommitted(budget: CopilotBudget): number {
  return budget.spent + budget.reserved;
}

export function budgetExhausted(budget: CopilotBudget | null | undefined): boolean {
  if (!budget) return false;
  return budget.remaining <= 0 || budgetCommitted(budget) >= budget.limit - 1e-9;
}

export function budgetWarning(budget: CopilotBudget | null | undefined): boolean {
  if (!budget) return false;
  return budget.warning_active || budgetCommitted(budget) >= budget.warning - 1e-9 || budgetExhausted(budget);
}

export function runGateReason(
  budget: CopilotBudget | null | undefined,
  budgetError?: string | null,
): string | null {
  if (!budget) return budgetError || "Chưa tải được ngân sách Copilot — tạm khóa điều tra, thao tác thủ công vẫn dùng được.";
  const policyReason = enginePolicyReason(budget.engine_policy);
  if (policyReason) return policyReason;
  if (budgetExhausted(budget)) return "Đã chạm trần ngân sách Copilot $2.00/tháng — chỉ còn thao tác thủ công.";
  return null;
}

function normalizeBudget(raw: unknown): CopilotBudget {
  const o = isObj(raw) ? raw : {};
  return {
    month: str(o.month) ?? "",
    limit: num(o.limit, 2),
    warning: num(o.warning, 1.6),
    spent: num(o.spent, 0),
    reserved: num(o.reserved, 0),
    remaining: num(o.remaining, 0),
    warning_active: bool(o.warning_active),
    engine_policy: normalizePolicy(o.engine_policy),
  };
}

function normalizeCase(raw: unknown): CopilotCase {
  const o = isObj(raw) ? raw : {};
  const rawSource = str(o.source_kind);
  const rawScope = str(o.target_scope_level);
  const rawFeedbackKind = str(o.feedback_kind);
  return {
    id: num(o.id, 0),
    source_kind: rawSource === "feedback" ? "feedback" : "schedule",
    schedule_key: str(o.schedule_key),
    feedback_kind: rawFeedbackKind === "rating" || rawFeedbackKind === "citation" ? rawFeedbackKind : null,
    feedback_id: numOrNull(o.feedback_id),
    target_doc_id: str(o.target_doc_id),
    target_scope_level:
      rawScope === "document" || rawScope === "article" || rawScope === "clause" || rawScope === "point" || rawScope === "annex"
        ? rawScope
        : null,
    target_provision_ref: str(o.target_provision_ref),
    check_as_of_date: str(o.check_as_of_date),
    status: str(o.status) ?? "open",
    due_at: str(o.due_at),
    closed_at: str(o.closed_at),
    closed_by_account_id: numOrNull(o.closed_by_account_id),
    created_at: str(o.created_at),
  };
}

function normalizeFeedback(raw: unknown): FeedbackRef {
  const o = isObj(raw) ? raw : {};
  return {
    kind: str(o.kind) === "rating" ? "rating" : "citation",
    id: num(o.id, 0),
    trace_id: num(o.trace_id, 0),
    trace_status: str(o.trace_status),
    intent: str(o.intent),
    address: str(o.address),
    note: str(o.note),
    rating: numOrNull(o.rating),
    chunk_id: str(o.chunk_id),
    reason: str(o.reason),
    created_at: str(o.created_at),
  };
}

function normalizeEvidence(raw: unknown): CopilotEvidence {
  const o = isObj(raw) ? raw : {};
  return {
    id: num(o.id, 0),
    case_id: num(o.case_id, 0),
    run_id: numOrNull(o.run_id),
    source_origin: str(o.source_origin) ?? "",
    evidence_kind: str(o.evidence_kind) ?? "unknown",
    facts: arr(o.facts).filter(isObj) as unknown as EvidenceFact[],
    url: str(o.url),
    final_url: str(o.final_url),
    accessed_at: str(o.accessed_at),
    http_status: numOrNull(o.http_status),
    content_type: str(o.content_type),
    sha256: str(o.sha256),
    byte_length: numOrNull(o.byte_length),
    storage_relpath: str(o.storage_relpath),
    excerpt_text: str(o.excerpt_text),
    pinned_for_approval: bool(o.pinned_for_approval),
  };
}

function normalizeExcerpt(raw: unknown): CopilotExcerpt {
  const o = isObj(raw) ? raw : {};
  return {
    id: num(o.id, 0),
    case_id: num(o.case_id, 0),
    source_field: str(o.source_field) ?? "",
    redacted_text: str(o.redacted_text) ?? "",
    approved_by_account_id: num(o.approved_by_account_id, 0),
    approved_at: str(o.approved_at) ?? "",
    revoked_at: str(o.revoked_at),
  };
}

export function normalizeDraft(raw: unknown): DraftDecision {
  const o = isObj(raw) ? raw : {};
  const claims = arr(o.claims).filter(isObj).map((c) => ({
    statement: str(c.statement) ?? "",
    evidence_ids: idList(c.evidence_ids),
    locator: str(c.locator) ?? "",
  }));
  const missing = arr(o.missing_items).filter((x): x is string => typeof x === "string");
  return {
    verdict: str(o.verdict) ?? "unverified",
    check_as_of_date: str(o.check_as_of_date) ?? "",
    summary: str(o.summary) ?? "",
    proposed_action: str(o.proposed_action) ?? "",
    claims,
    missing_items: missing,
    policy_violations: arr(o.policy_violations).filter((x): x is string => typeof x === "string"),
  };
}

function normalizeApproval(raw: unknown): CopilotApproval {
  const o = isObj(raw) ? raw : {};
  return {
    id: num(o.id, 0),
    case_id: num(o.case_id, 0),
    run_id: numOrNull(o.run_id),
    approval_mode: str(o.approval_mode) === "ai_assisted" ? "ai_assisted" : "manual",
    supersedes_approval_id: numOrNull(o.supersedes_approval_id),
    approved_by_account_id: numOrNull(o.approved_by_account_id),
    decision: normalizeDraft(o.decision),
    conflict_resolutions: arr(o.conflict_resolutions).filter(isObj).map((r) => ({
      conflicting_evidence_ids: idList(r.conflicting_evidence_ids),
      resolving_evidence_ids: idList(r.resolving_evidence_ids),
      reason: str(r.reason) ?? "",
    })),
    evidence_ids: idList(o.evidence_ids),
    approved_at: str(o.approved_at),
  };
}

export function normalizeRun(raw: unknown): CopilotRun {
  const o = isObj(raw) ? raw : {};
  return {
    id: num(o.id, 0),
    case_id: num(o.case_id, 0),
    engine_mode: str(o.engine_mode) ?? "",
    status: str(o.status) ?? "running",
    step_count: num(o.step_count, 0),
    tool_call_count: num(o.tool_call_count, 0),
    cost_usd: num(o.cost_usd, 0),
    cost_unknown: bool(o.cost_unknown),
    last_call_uncertain: bool(o.last_call_uncertain),
    cancel_requested_at: str(o.cancel_requested_at),
    state: isObj(o.state) ? o.state : {},
    draft: isObj(o.draft) ? normalizeDraft(o.draft) : null,
  };
}

export function isTerminalRunStatus(status: string | null | undefined): boolean {
  return (
    status === "draft_ready" ||
    status === "unverified" ||
    status === "stopped" ||
    status === "error" ||
    status === "paused_restart" ||
    status === "paused_budget"
  );
}

export async function getBudget(): Promise<CopilotBudget> {
  const raw = await call<unknown>("GET", "/api/admin/copilot/budget", undefined, { expireOn401: false });
  return normalizeBudget(raw);
}

export async function listCases(options: { expireOn401?: boolean } = {}): Promise<CopilotCase[]> {
  const raw = await call<unknown>("GET", "/api/admin/copilot/cases", undefined, options);
  return arr(raw).map(normalizeCase);
}

export async function openCaseFromFeedback(feedbackKind: string, feedbackId: number): Promise<CopilotCase> {
  const raw = await call<unknown>("POST", "/api/admin/copilot/cases/from-feedback", {
    feedback_kind: feedbackKind,
    feedback_id: feedbackId,
  });
  return normalizeCase(raw);
}

export async function getCaseDetail(caseId: number): Promise<CopilotCaseDetail> {
  const raw = await call<unknown>("GET", `/api/admin/copilot/cases/${caseId}`);
  const o = isObj(raw) ? raw : {};
  const resolutionRaw = o.feedback_resolution;
  return {
    case: normalizeCase(o.case),
    feedback: isObj(o.feedback) ? normalizeFeedback(o.feedback) : null,
    evidences: arr(o.evidences).map(normalizeEvidence),
    excerpts: arr(o.excerpts).map(normalizeExcerpt),
    approvals: arr(o.approvals).map(normalizeApproval),
    feedback_resolution: isObj(resolutionRaw)
      ? {
          feedback_kind: str(resolutionRaw.feedback_kind) === "rating" ? "rating" : "citation",
          feedback_id: num(resolutionRaw.feedback_id, 0),
          resolved_by_account_id: numOrNull(resolutionRaw.resolved_by_account_id),
          resolved_at: str(resolutionRaw.resolved_at),
          resolution_note: str(resolutionRaw.resolution_note),
          linked_case_id: numOrNull(resolutionRaw.linked_case_id),
        }
      : null,
    latest_run: isObj(o.latest_run) ? normalizeRun(o.latest_run) : null,
  };
}

export async function addExcerpt(caseId: number, sourceField: string, redactedText: string): Promise<CopilotExcerpt> {
  const raw = await call<unknown>("POST", `/api/admin/copilot/cases/${caseId}/excerpts`, {
    source_field: sourceField,
    redacted_text: redactedText,
  });
  return normalizeExcerpt(raw);
}

export async function revokeExcerpt(caseId: number, excerptId: number): Promise<CopilotExcerpt> {
  const raw = await call<unknown>("POST", `/api/admin/copilot/cases/${caseId}/excerpts/${excerptId}/revoke`, {});
  return normalizeExcerpt(raw);
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = typeof reader.result === "string" ? reader.result : "";
      const comma = result.indexOf(",");
      resolve(comma >= 0 ? result.slice(comma + 1) : result);
    };
    reader.onerror = () => reject(reader.error ?? new Error("Không đọc được tệp nguồn."));
    reader.readAsDataURL(file);
  });
}

export async function addEvidence(caseId: number, input: EvidenceInput): Promise<CopilotEvidence> {
  const body: Record<string, unknown> = {
    evidence_kind: input.evidence_kind,
    url: input.url,
    accessed_at: input.accessed_at,
    excerpt_text: input.excerpt_text || undefined,
    facts: input.facts,
  };
  if (input.file) {
    body.filename = input.file.name;
    body.content_base64 = await fileToBase64(input.file);
  }
  const raw = await call<unknown>("POST", `/api/admin/copilot/cases/${caseId}/evidence`, body);
  return normalizeEvidence(raw);
}

export async function closeCase(caseId: number): Promise<void> {
  await call<unknown>("POST", `/api/admin/copilot/cases/${caseId}/close`, {});
}

export async function startRun(caseId: number, engineMode?: EngineMode | null): Promise<CopilotRun> {
  const body: Record<string, unknown> = {};
  if (engineMode) body.engine_mode = engineMode;
  const raw = await call<unknown>("POST", `/api/admin/copilot/cases/${caseId}/runs`, body);
  return normalizeRun(raw);
}

export async function stopRun(runId: number): Promise<CopilotRun> {
  const raw = await call<unknown>("POST", `/api/admin/copilot/runs/${runId}/stop`, {});
  return normalizeRun(raw);
}

export async function resumeRun(runId: number): Promise<CopilotRun> {
  const raw = await call<unknown>("POST", `/api/admin/copilot/runs/${runId}/resume`, {});
  return normalizeRun(raw);
}

function toApiDraft(draft: DraftDecision): Record<string, unknown> {
  return {
    verdict: draft.verdict,
    check_as_of_date: draft.check_as_of_date || null,
    summary: draft.summary,
    proposed_action: draft.proposed_action,
    claims: draft.claims.map((claim) => ({
      statement: claim.statement,
      evidence_ids: claim.evidence_ids,
      locator: claim.locator,
    })),
    missing_items: draft.missing_items,
    policy_violations: draft.policy_violations,
  };
}

export async function approveCase(caseId: number, input: ApprovalInput): Promise<CopilotApproval> {
  const snapshot = input.agent_draft_snapshot ?? (input.approval_mode === "ai_assisted" ? input.decision : null);
  const body: Record<string, unknown> = {
    approval_mode: input.approval_mode,
    decision: toApiDraft(input.decision),
    conflict_resolutions: input.conflict_resolutions,
  };
  if (input.run_id != null) body.run_id = input.run_id;
  if (input.supersedes_approval_id != null) body.supersedes_approval_id = input.supersedes_approval_id;
  if (snapshot) body.agent_draft_snapshot = toApiDraft(snapshot);
  const raw = await call<unknown>("POST", `/api/admin/copilot/cases/${caseId}/approve`, body);
  return normalizeApproval(raw);
}

export async function closeFeedback(
  kind: string,
  feedbackId: number,
  payload: { resolution_note?: string; linked_case_id?: number } = {},
): Promise<void> {
  await call<unknown>("POST", `/api/admin/copilot/feedback/${kind}/${feedbackId}/close`, payload);
}

export async function syncSchedule(): Promise<void> {
  await call<unknown>("POST", "/api/admin/copilot/schedule/sync", {});
}

export async function downloadExportCsv(): Promise<Blob> {
  const res = await fetch("/api/admin/copilot/export.csv", { method: "GET" });
  if (!res.ok) {
    const payload: unknown = await res.json().catch(() => null);
    const detail = isObj(payload) && typeof payload.detail === "string" ? payload.detail : "";
    if (res.status === 401) reportUnauthorized();
    throw new ApiError(res.status, detail);
  }
  return res.blob();
}

const normalizeConfirmation = (c: Record<string, unknown>): ProposedConfirmation => ({
  action: str(c.action) ?? "",
  kind: str(c.kind) ?? "",
  title: str(c.title) ?? "",
  description: str(c.description) ?? "",
  impact: str(c.impact) ?? "",
  method: str(c.method) ?? "POST",
  endpoint: str(c.endpoint),
  body: isObj(c.body) ? c.body : {},
  payload: isObj(c.payload) ? c.payload : {},
  case_id: numOrNull(c.case_id),
  feedback_kind: str(c.feedback_kind),
  feedback_id: numOrNull(c.feedback_id),
  account_id: numOrNull(c.account_id),
  missing_context: arr(c.missing_context).filter((x): x is string => typeof x === "string"),
});

function normalizeUiAction(raw: unknown): CompanionUiAction | null {
  if (!isObj(raw)) return null;
  return {
    type: str(raw.type) ?? "",
    action: str(raw.action) ?? str(raw.type) ?? "",
    tab: str(raw.tab),
    case_id: numOrNull(raw.case_id),
    run_id: numOrNull(raw.run_id),
    feedback_kind: str(raw.feedback_kind),
    feedback_id: numOrNull(raw.feedback_id),
    filter: isObj(raw.filter)
      ? Object.fromEntries(Object.entries(raw.filter).filter(([, v]) => typeof v === "boolean")) as Record<string, boolean>
      : null,
  };
}

function normalizeRunInfo(raw: unknown): CompanionRunInfo | null {
  if (!isObj(raw)) return null;
  return {
    case_id: num(raw.case_id, 0),
    run_id: numOrNull(raw.run_id),
    status: str(raw.status),
    engine_mode: str(raw.engine_mode),
  };
}

function normalizeCompanionBudget(raw: unknown): CompanionBudget | null {
  if (!isObj(raw)) return null;
  return {
    month: str(raw.month) ?? "",
    spent_usd: num(raw.spent_usd, 0),
    reserved_usd: num(raw.reserved_usd, 0),
    limit_usd: num(raw.limit_usd, 2),
    warning_usd: num(raw.warning_usd, 1.6),
    remaining_usd: num(raw.remaining_usd, 0),
    warning_active: bool(raw.warning_active),
  };
}

export async function sendCompanionMessage(
  message: string,
  context: CompanionContext,
  uiMode?: "docked" | "float" | "collapsed",
): Promise<CompanionReply> {
  const raw = await call<unknown>("POST", "/api/admin/copilot/companion/message", {
    message,
    ...(uiMode ? { ui_mode: uiMode } : {}),
    context,
  });
  const o = isObj(raw) ? raw : {};
  const confirmations = arr(o.proposed_confirmations).filter(isObj).map(normalizeConfirmation);
  return {
    kind: str(o.kind) ?? "local_reply",
    reply: str(o.reply) ?? "",
    llm_used: bool(o.llm_used),
    cost_usd: num(o.cost_usd, 0),
    privacy_blocked: bool(o.privacy_blocked),
    ui_action: normalizeUiAction(o.ui_action),
    proposed_confirmations: confirmations,
    run: normalizeRunInfo(o.run),
    budget: normalizeCompanionBudget(o.budget),
  };
}

export async function proposeConfirmWrite(confirmation: ProposedConfirmation): Promise<void> {
  const { action, case_id, feedback_kind, feedback_id, account_id } = confirmation;
  const data = Object.keys(confirmation.payload).length ? confirmation.payload : confirmation.body;
  if (action === "approve_case" || action === "approve_amendment") {
    if (case_id == null) throw new ApiError(400, "Thẻ xác nhận thiếu mã hồ sơ.");
    const decision = normalizeDraft(isObj(data.decision) ? data.decision : data);
    const runId = numOrNull(data.run_id);
    const snapshot = isObj(data.agent_draft_snapshot) ? normalizeDraft(data.agent_draft_snapshot) : null;
    await approveCase(case_id, {
      approval_mode: data.approval_mode === "ai_assisted" || runId != null ? "ai_assisted" : "manual",
      run_id: runId ?? undefined,
      agent_draft_snapshot: snapshot ?? (runId != null ? decision : undefined),
      supersedes_approval_id: action === "approve_amendment" ? numOrNull(data.supersedes_approval_id) ?? undefined : undefined,
      decision,
      conflict_resolutions: arr(data.conflict_resolutions).filter(isObj).map((r) => ({
        conflicting_evidence_ids: idList(r.conflicting_evidence_ids),
        resolving_evidence_ids: idList(r.resolving_evidence_ids),
        reason: str(r.reason) ?? "",
      })),
    });
    return;
  }
  if (action === "close_feedback") {
    if (!feedback_kind || feedback_id == null) {
      throw new ApiError(400, "Thẻ xác nhận thiếu thông tin phản hồi.");
    }
    await closeFeedback(feedback_kind, feedback_id, {
      resolution_note: str(data.resolution_note) ?? undefined,
      linked_case_id: case_id ?? undefined,
    });
    return;
  }
  if (action === "close_case") {
    if (case_id == null) throw new ApiError(400, "Thẻ xác nhận thiếu mã hồ sơ.");
    await closeCase(case_id);
    return;
  }
  if (action === "lock_account" || action === "unlock_account") {
    if (account_id == null) throw new ApiError(400, "Thẻ xác nhận thiếu mã tài khoản.");
    await call<unknown>("POST", `/api/admin/accounts/${account_id}/lock`, { locked: action === "lock_account" });
    return;
  }
  throw new ApiError(400, "Thẻ xác nhận không có thao tác ghi được hỗ trợ.");
}

function parseSseBlock(block: string): CopilotRunEvent | null {
  const lines = block.split(/\r?\n/);
  let eventName = "";
  let idRaw = "";
  const dataLines: string[] = [];
  for (const line of lines) {
    if (!line || line.startsWith(":")) continue;
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    const value = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
    if (field === "event") eventName = value;
    else if (field === "id") idRaw = value;
    else if (field === "data") dataLines.push(value);
  }
  if (!dataLines.length && !eventName) return null;
  const rawData = dataLines.join("\n");
  let parsed: unknown = {};
  if (rawData) {
    try {
      parsed = JSON.parse(rawData);
    } catch {
      parsed = {};
    }
  }
  const data: Record<string, unknown> = isObj(parsed) ? parsed : {};
  const seq = idRaw !== "" ? numOrNull(idRaw) : null;
  return { seq, type: eventName || "message", data };
}

export async function* streamRunEvents(
  runId: number,
  lastEventId: number | null,
  signal: AbortSignal,
): AsyncGenerator<CopilotRunEvent> {
  const headers: Record<string, string> = { Accept: "text/event-stream" };
  if (lastEventId != null) headers["Last-Event-ID"] = String(lastEventId);
  const res = await fetch(`/api/admin/copilot/runs/${runId}/stream`, {
    method: "GET",
    headers,
    signal,
  });
  if (!res.ok) {
    const payload: unknown = await res.json().catch(() => null);
    const detail = isObj(payload) && typeof payload.detail === "string" ? payload.detail : "";
    if (res.status === 401) reportUnauthorized();
    throw new ApiError(res.status, detail);
  }
  const consume = async function* (chunks: AsyncIterable<string>): AsyncGenerator<CopilotRunEvent> {
    let buffer = "";
    for await (const chunk of chunks) {
      buffer += chunk;
      let split = buffer.search(/\r?\n\r?\n/);
      while (split !== -1) {
        const block = buffer.slice(0, split);
        buffer = buffer.slice(split).replace(/^\r?\n\r?\n/, "");
        const ev = parseSseBlock(block);
        if (ev) yield ev;
        split = buffer.search(/\r?\n\r?\n/);
      }
    }
    if (buffer.trim()) {
      const ev = parseSseBlock(buffer);
      if (ev) yield ev;
    }
  };
  if (res.body) {
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    const chunks = (async function* () {
      try {
        while (true) {
          const { done, value } = await reader.read();
          if (done) return;
          yield decoder.decode(value, { stream: true });
        }
      } finally {
        reader.releaseLock();
      }
    })();
    yield* consume(chunks);
  } else {
    const text = await res.text();
    yield* consume((async function* () {
      yield text;
    })());
  }
}
