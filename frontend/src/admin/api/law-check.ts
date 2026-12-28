import { call } from "../lib/api";

export type LawCheckStatus =
  | "running"
  | "up_to_date"
  | "outdated"
  | "repealed"
  | "unverified"
  | "error";

export interface AmendingDoc {
  doc_number: string;
  title: string;
  effective_on: string | null;
  url: string | null;
  note: string;
}

export interface LawSource {
  url: string;
  title: string;
  snippet: string;
  domain: string;
}

export interface LawCheckResult {
  id: number;
  doc_id: string;
  provision_ref: string | null;
  trigger_kind: "manual" | "scheduled";
  status: LawCheckStatus;
  summary: string;
  amending_docs: AmendingDoc[];
  sources: LawSource[];
  cost_usd: number;
  checked_at: string;
  completed_at: string | null;
  acknowledged_at: string | null;
}

export interface LawCheckSchedule {
  enabled: boolean;
  interval_days: number;
  last_run_at: string | null;
  next_run_at: string | null;
  last_status: string;
  last_summary: Record<string, unknown>;
  updated_at: string;
}

export interface LawCheckDocument {
  doc_id: string;
  number: string;
  title: string;
  corpus_status: string;
  effective: string | null;
  loaded: boolean;
  latest_check: LawCheckResult | null;
}

export interface LawCheckJob {
  mode: "single" | "all";
  trigger_kind: "manual" | "scheduled";
  total: number;
  completed: number;
  current_doc_id: string | null;
  outdated_count: number;
  repealed_count: number;
  up_to_date_count: number;
  unverified_count: number;
  error_count: number;
  cost_usd: number;
  started_at: string | null;
  stop_requested: boolean;
  last_error: string | null;
}

export interface LawCheckOverview {
  documents: LawCheckDocument[];
  schedule: LawCheckSchedule;
  active_job: LawCheckJob | null;
}

export interface LawProvisionItem {
  id: string | null;
  address: string | null;
  kind: string;
}

export const getLawCheckOverview = () =>
  call<LawCheckOverview>("GET", "/api/admin/law-check/documents");

export const getDocumentProvisions = (docId: string) =>
  call<LawProvisionItem[]>("GET", `/api/admin/law-check/documents/${encodeURIComponent(docId)}/provisions`);

export const getLawCheckResults = (docId?: string, limit = 20) => {
  const params = new URLSearchParams({ limit: String(limit) });
  if (docId) params.set("doc_id", docId);
  return call<LawCheckResult[]>("GET", `/api/admin/law-check/results?${params.toString()}`);
};

export const runLawCheck = (body: {
  mode: "single" | "all";
  doc_id?: string;
  provision_ref?: string | null;
}) =>
  call<{ mode: "single" | "all"; result: LawCheckResult | null; active_job: LawCheckJob | null }>(
    "POST",
    "/api/admin/law-check/run",
    body,
  );

export const stopLawCheck = () =>
  call<{ stop_requested: boolean; active_job: LawCheckJob | null }>(
    "POST",
    "/api/admin/law-check/stop",
  );

export const updateLawCheckSchedule = (body: { enabled?: boolean; interval_days?: number }) =>
  call<LawCheckSchedule>("PUT", "/api/admin/law-check/schedule", body);

export const acknowledgeLawCheckResult = (resultId: number) =>
  call<LawCheckResult>("POST", `/api/admin/law-check/results/${resultId}/ack`);
