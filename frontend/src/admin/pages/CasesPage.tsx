import { latestValue, pickString } from "../lib/run-events";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronRight,
  Download,
  FolderKanban,
  History,
  Play,
  Plus,
  RefreshCw,
  Search,
  ShieldAlert,
  Square,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { Badge } from "../components/table";
import { usd } from "../lib/format";
import { errorText, useCopilot } from "../lib/copilot-controller";
import {
  addEvidence,
  addExcerpt,
  approveCase,
  closeCase,
  closeFeedback,
  downloadExportCsv,
  revokeExcerpt,
  syncSchedule,
  type ConflictResolution,
  type CopilotApproval,
  type CopilotCaseDetail,
  type CopilotEvidence,
  type CopilotExcerpt,
  type CopilotRun,
  type CopilotRunEvent,
  type DraftDecision,
  type EngineMode,
  type EvidenceFact,
} from "../api/copilot";

const input =
  "h-9 w-full rounded-lg border border-line-2 bg-surface px-2.5 text-[13px] text-ink outline-none transition-colors focus:border-brand-500";
const textarea =
  "w-full rounded-lg border border-line-2 bg-surface px-2.5 py-2 text-[13px] text-ink outline-none transition-colors focus:border-brand-500";
const btn =
  "inline-flex h-8 items-center justify-center gap-1.5 rounded-lg border border-line-2 bg-surface px-3 text-[12.5px] font-semibold text-ink-soft transition-colors hover:border-brand-400 hover:bg-surface-2 hover:text-ink disabled:cursor-not-allowed disabled:opacity-50";
const btnGhost =
  "inline-flex h-8 items-center justify-center gap-1.5 rounded-lg border border-transparent bg-transparent px-2.5 text-[12.5px] font-semibold text-ink-mute transition-colors hover:bg-surface-2 hover:text-ink disabled:cursor-not-allowed disabled:opacity-50";
const btnPrimary =
  "inline-flex h-8 items-center justify-center gap-1.5 rounded-lg border border-brand-700 bg-brand-700 px-3 text-[12.5px] font-semibold text-white transition-colors hover:border-brand-600 hover:bg-brand-600 disabled:cursor-not-allowed disabled:opacity-50";
const btnDanger =
  "inline-flex h-8 items-center justify-center gap-1.5 rounded-lg border border-err bg-err-bg px-3 text-[12.5px] font-semibold text-err transition-colors disabled:cursor-not-allowed disabled:opacity-50";
const labelCls = "flex flex-col gap-1 text-[12px] font-semibold text-ink-soft";

type CaseDetailTab = "overview" | "evidence" | "approve";

const SOURCE_LABEL: Record<string, string> = {
  schedule: "Rà soát theo lịch",
  feedback: "Phản hồi người dùng",
};

const STATUS_LABEL: Record<string, string> = {
  open: "Cần điều tra",
  unverified: "Chưa xác minh",
  ready_for_review: "Chờ duyệt",
  approved: "Đã duyệt",
  closed: "Đã đóng",
};

const STATUS_DOT: Record<string, string> = {
  open: "bg-ink-faint",
  unverified: "bg-st-warning",
  ready_for_review: "bg-brand-500",
  approved: "bg-ok",
  closed: "bg-line-2",
};

const EVIDENCE_KIND_LABEL: Record<string, string> = {
  full_text: "Toàn văn gốc",
  metadata_property: "Trang thuộc tính / tóm tắt hiệu lực",
  effectivity_history: "Lịch sử / lược đồ hiệu lực",
  amending_act: "Văn bản sửa đổi",
  repealing_act: "Văn bản bãi bỏ / thay thế",
  consolidated_act: "Văn bản hợp nhất (VBHN)",
  official_gazette: "Công báo chính thức",
  corpus_snapshot: "Bản chụp corpus nội bộ",
  blocked_or_unreadable: "Nguồn bị chặn / không đọc được",
};

const SCOPE_LABEL: Record<string, string> = {
  document: "Toàn văn bản",
  article: "Điều",
  clause: "Khoản",
  point: "Điểm",
  annex: "Phụ lục",
};

const EFFECT_LABEL: Record<string, string> = {
  unchanged: "Không thay đổi",
  amended: "Sửa đổi",
  repealed: "Bãi bỏ",
  replaced: "Thay thế",
  suspended: "Đình chỉ",
};

const VERDICT_LABEL: Record<string, string> = {
  verified_no_change: "Không thay đổi",
  verified_changed: "Có thay đổi",
  unverified: "Chưa xác minh",
  triage_only: "Phân loại sơ bộ",
};

const RUN_STATUS_LABEL: Record<string, string> = {
  running: "Đang điều tra",
  draft_ready: "Đã có nháp",
  unverified: "Chưa xác minh",
  stopped: "Đã dừng",
  paused_restart: "Tạm dừng sau khởi động lại",
  paused_budget: "Tạm dừng do ngân sách",
  error: "Lỗi",
};

const EVIDENCE_KINDS = Object.keys(EVIDENCE_KIND_LABEL);
const SCOPES = Object.keys(SCOPE_LABEL);
const EFFECTS = Object.keys(EFFECT_LABEL);
const VERDICTS = Object.keys(VERDICT_LABEL);

const todayVN = () =>
  new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Ho_Chi_Minh" }).format(new Date());

const when = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" }) : "—";

const shortDate = (iso?: string | null) => {
  if (!iso) return "—";
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  return m ? `${m[3]}/${m[2]}/${m[1]}` : iso;
};

function StatusDot({ status }: { status: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap text-[12px] font-semibold text-ink-soft">
      <span className={`size-1.5 shrink-0 rounded-full ${STATUS_DOT[status] ?? "bg-brand-500"}`} />
      {STATUS_LABEL[status] ?? status}
    </span>
  );
}

function factInline(f: EvidenceFact): string {
  const parts: string[] = [];
  if (f.target_doc_id) parts.push(String(f.target_doc_id));
  if (f.target_scope_level) {
    const scope = SCOPE_LABEL[f.target_scope_level] ?? f.target_scope_level;
    parts.push(f.target_provision_ref ? `${scope} ${f.target_provision_ref}` : scope);
  }
  if (f.effect) parts.push(EFFECT_LABEL[f.effect] ?? f.effect);
  if (f.effective_on) parts.push(`Hiệu lực ${shortDate(f.effective_on)}`);
  if (f.history_through) parts.push(`Xác minh tới ${shortDate(f.history_through)}`);
  if (f.locator) parts.push(f.locator);
  return parts.join(" · ");
}

function EvidenceRow({ ev }: { ev: CopilotEvidence }) {
  const origin =
    ev.source_origin === "admin_manual"
      ? "Admin bổ sung"
      : ev.source_origin === "fetcher"
        ? "Copilot thu thập"
        : ev.source_origin || "Nguồn";
  return (
    <article className="border-b border-line py-3.5 text-[13px] last:border-b-0">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-semibold text-ink">
            {EVIDENCE_KIND_LABEL[ev.evidence_kind] ?? ev.evidence_kind}
          </span>
          <span className="text-[12px] text-ink-faint">
            {origin} · {when(ev.accessed_at)}
          </span>
        </div>
        <span className="font-mono text-[11.5px] text-ink-faint">
          #{ev.id}
          {ev.http_status != null ? ` · HTTP ${ev.http_status}` : ""}
        </span>
      </div>
      {(ev.url || ev.final_url) && (
        <p className="mt-1 break-all font-mono text-[12px] text-brand-600">{ev.final_url || ev.url}</p>
      )}
      {ev.excerpt_text && (
        <blockquote className="mt-2 whitespace-pre-wrap rounded-r-lg border-l-2 border-brand-500 bg-surface-2 px-3 py-2 text-[13px] text-ink-body">
          {ev.excerpt_text}
        </blockquote>
      )}
      {ev.facts.length > 0 && (
        <ul className="mt-2 space-y-1 text-[12px] text-ink-mute">
          {ev.facts.map((f, i) => (
            <li key={i}>{factInline(f)}</li>
          ))}
        </ul>
      )}
    </article>
  );
}

interface FactDraft {
  targetDoc: string;
  scope: string;
  provision: string;
  locator: string;
  effect: string;
  effectiveOn: string;
  historyThrough: string;
}

const blankFact = (defaultTarget = "", defaultLocator = "Toàn văn"): FactDraft => ({
  targetDoc: defaultTarget,
  scope: "document",
  provision: "",
  locator: defaultLocator,
  effect: "unchanged",
  effectiveOn: "",
  historyThrough: "",
});

const isBlankFact = (f: FactDraft, defaultTarget = "") =>
  (!f.targetDoc.trim() || f.targetDoc.trim() === defaultTarget.trim())
  && !f.provision.trim()
  && (!f.locator.trim() || f.locator.trim() === "Toàn văn")
  && !f.effectiveOn && !f.historyThrough
  && f.effect === "unchanged" && f.scope === "document";

function factFromDraft(f: FactDraft): EvidenceFact {
  return {
    target_doc_id: f.targetDoc.trim(),
    target_scope_level: f.scope as EvidenceFact["target_scope_level"],
    target_provision_ref: f.provision.trim() || null,
    locator: f.locator.trim(),
    effect: f.effect as EvidenceFact["effect"],
    effective_on: f.effectiveOn || null,
    history_through: f.historyThrough || null,
  };
}

function EvidenceForm({
  caseId,
  defaultTargetDoc,
  onAdded,
  onCancel,
}: {
  caseId: number;
  defaultTargetDoc: string;
  onAdded: () => void;
  onCancel?: () => void;
}) {
  const [url, setUrl] = useState("");
  const [accessedAt, setAccessedAt] = useState(todayVN);
  const [kind, setKind] = useState("effectivity_history");
  const [excerpt, setExcerpt] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [facts, setFacts] = useState<FactDraft[]>([blankFact(defaultTargetDoc)]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const patchFact = (index: number, patch: Partial<FactDraft>) => {
    setFacts((prev) => prev.map((f, i) => (i === index ? { ...f, ...patch } : f)));
  };

  const clearFile = () => {
    setFile(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setOk(null);
    if (!url.trim() || !accessedAt) {
      setError("Nhập URL nguồn và ngày truy cập.");
      return;
    }
    const factDrafts = facts.filter((f) => !isBlankFact(f, defaultTargetDoc));
    for (const f of factDrafts) {
      if (!f.targetDoc.trim()) {
        setError("Nhập văn bản chịu tác động cho dữ kiện đối chiếu.");
        return;
      }
      if (f.scope !== "document" && !f.provision.trim()) {
        setError("Nhập điều/khoản/điểm/phụ lục cho dữ kiện có phạm vi dưới cấp văn bản.");
        return;
      }
      if (!f.locator.trim()) {
        setError("Nhập vị trí trích dẫn (locator) trong nguồn.");
        return;
      }
    }
    setBusy(true);
    try {
      await addEvidence(caseId, {
        evidence_kind: kind,
        url: url.trim(),
        accessed_at: accessedAt,
        excerpt_text: excerpt.trim(),
        facts: factDrafts.map(factFromDraft),
        file,
      });
      setOk("Đã lưu nguồn thủ công.");
      setUrl("");
      setExcerpt("");
      clearFile();
      setFacts([blankFact(defaultTargetDoc)]);
      onAdded();
    } catch (err) {
      // Giữ nguyên dữ liệu đang nhập khi backend trả lỗi nghiệp vụ 422.
      setError(errorText(err, "Không lưu được nguồn thủ công."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      onSubmit={submit}
      aria-label="Bổ sung nguồn thủ công"
      className="space-y-3 rounded-xl border border-line bg-paper p-4"
    >
      <div className="flex items-center justify-between gap-2">
        <h4 className="text-[13px] font-bold text-ink">Thêm nguồn thủ công</h4>
        <button
          type="button"
          className={btnGhost}
          onClick={() => setFacts((f) => [...f, blankFact(defaultTargetDoc)])}
        >
          <Plus className="size-3.5" /> Thêm điều khoản / dữ kiện
        </button>
      </div>

      <div className="grid gap-3 md:grid-cols-2">
        <label className={labelCls}>
          URL nguồn chính thức
          <input
            className={input}
            type="url"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://vbpl.vn/…"
            required
          />
        </label>
        <label className={labelCls}>
          Ngày truy cập
          <input
            className={input}
            type="date"
            value={accessedAt}
            onChange={(e) => setAccessedAt(e.target.value)}
            required
          />
        </label>
        <label className={labelCls}>
          Loại bằng chứng
          <select className={input} value={kind} onChange={(e) => setKind(e.target.value)}>
            {EVIDENCE_KINDS.map((k) => (
              <option key={k} value={k}>
                {EVIDENCE_KIND_LABEL[k]}
              </option>
            ))}
          </select>
        </label>
        <div className={labelCls}>
          <span>Tệp nguồn (tuỳ chọn)</span>
          <div className="flex h-9 items-center gap-2 rounded-lg border border-dashed border-line-2 bg-surface-2 px-2.5 transition-colors focus-within:border-brand-500 hover:border-brand-400">
            <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
              <input
                ref={fileInputRef}
                type="file"
                aria-label="Tệp nguồn (tuỳ chọn)"
                className="sr-only"
                onChange={(e) => setFile(e.target.files?.[0] ?? null)}
              />
              <span className="inline-flex shrink-0 items-center gap-1 text-[12px] font-semibold text-brand-700">
                <Upload className="size-3.5" /> Chọn tệp
              </span>
              <span className={`truncate text-[12.5px] font-normal ${file ? "text-ink" : "text-ink-mute"}`}>
                {file ? file.name : "PDF, HTML, ảnh…"}
              </span>
            </label>
            {file && (
              <button
                type="button"
                aria-label="Xoá tệp đã chọn"
                onClick={clearFile}
                className="inline-flex size-6 shrink-0 items-center justify-center rounded text-ink-faint hover:bg-surface hover:text-ink"
              >
                <X className="size-3.5" />
              </button>
            )}
          </div>
        </div>
      </div>

      <label className={labelCls}>
        Trích đoạn đối chiếu
        <textarea
          className={textarea}
          rows={2}
          value={excerpt}
          onChange={(e) => setExcerpt(e.target.value)}
          placeholder="Dán nguyên văn đoạn nguồn đã đối chiếu…"
        />
      </label>

      <div className="space-y-3 border-t border-line pt-3">
        {facts.map((f, index) => (
          <div
            key={index}
            className={index > 0 ? "space-y-2.5 border-t border-line pt-3" : "space-y-2.5"}
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-[12px] font-semibold text-ink-mute">Dữ kiện #{index + 1}</span>
              {facts.length > 1 && (
                <button
                  type="button"
                  className={btnGhost}
                  onClick={() => setFacts((prev) => prev.filter((_, i) => i !== index))}
                >
                  <Trash2 className="size-3.5" /> Bỏ
                </button>
              )}
            </div>
            <div className="grid gap-3 md:grid-cols-2">
              <label className={labelCls}>
                Văn bản chịu tác động (doc_id / số hiệu)
                <input
                  className={`${input} font-mono`}
                  value={f.targetDoc}
                  onChange={(e) => patchFact(index, { targetDoc: e.target.value })}
                  placeholder="168/2024/NĐ-CP"
                />
              </label>
              <label className={labelCls}>
                Cấp phạm vi
                <select
                  className={input}
                  value={f.scope}
                  onChange={(e) => patchFact(index, { scope: e.target.value })}
                >
                  {SCOPES.map((s) => (
                    <option key={s} value={s}>
                      {SCOPE_LABEL[s]}
                    </option>
                  ))}
                </select>
              </label>
              <label className={labelCls}>
                Điều / khoản / điểm / phụ lục
                <input
                  className={input}
                  value={f.provision}
                  onChange={(e) => patchFact(index, { provision: e.target.value })}
                  placeholder="Điều 7 Khoản 2"
                />
              </label>
              <label className={labelCls}>
                Tác động
                <select
                  className={input}
                  value={f.effect}
                  onChange={(e) => patchFact(index, { effect: e.target.value })}
                >
                  {EFFECTS.map((e) => (
                    <option key={e} value={e}>
                      {EFFECT_LABEL[e]}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div className="grid gap-3 md:grid-cols-3">
              <label className={labelCls}>
                Vị trí trong nguồn (locator)
                <input
                  className={input}
                  value={f.locator}
                  onChange={(e) => patchFact(index, { locator: e.target.value })}
                  placeholder="Trang 2, mục 3"
                />
              </label>
              <label className={labelCls}>
                Ngày có hiệu lực
                <input
                  className={input}
                  type="date"
                  value={f.effectiveOn}
                  onChange={(e) => patchFact(index, { effectiveOn: e.target.value })}
                />
              </label>
              <label className={labelCls}>
                Lịch sử xác minh tới
                <input
                  className={input}
                  type="date"
                  value={f.historyThrough}
                  onChange={(e) => patchFact(index, { historyThrough: e.target.value })}
                />
              </label>
            </div>
          </div>
        ))}
      </div>

      {error && (
        <p role="alert" className="text-[12.5px] font-semibold text-err">
          {error}
        </p>
      )}
      {ok && (
        <p role="status" className="text-[12.5px] font-semibold text-ok">
          {ok}
        </p>
      )}
      <div className="flex items-center justify-end gap-2 pt-1">
        {onCancel && (
          <button type="button" className={btnGhost} onClick={onCancel}>
            Đóng
          </button>
        )}
        <button type="submit" className={btnPrimary} disabled={busy}>
          <Upload className="size-3.5" /> {busy ? "Đang lưu…" : "Lưu nguồn thủ công"}
        </button>
      </div>
    </form>
  );
}

function ExcerptsEditor({
  caseId,
  excerpts,
  onChanged,
}: {
  caseId: number;
  excerpts: CopilotExcerpt[];
  onChanged: () => void;
}) {
  const [sourceField, setSourceField] = useState("note");
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);
  const [revokeError, setRevokeError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setOk(null);
    if (!text.trim()) {
      setError("Nhập nội dung trích đoạn đã che thông tin cá nhân.");
      return;
    }
    setBusy(true);
    try {
      await addExcerpt(caseId, sourceField.trim() || "note", text.trim());
      setText("");
      setOk("Đã thêm và duyệt trích đoạn.");
      onChanged();
    } catch (err) {
      setError(errorText(err, "Không lưu được trích đoạn."));
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (excerptId: number) => {
    setRevokeError(null);
    try {
      await revokeExcerpt(caseId, excerptId);
      onChanged();
    } catch (err) {
      setRevokeError(errorText(err, "Không thu hồi được trích đoạn."));
    }
  };

  return (
    <details
      aria-label="Trích đoạn gửi LLM"
      open={excerpts.length > 0}
      className="group border-t border-line pt-3"
    >
      <summary className="flex cursor-pointer list-none items-center gap-1.5 text-[12.5px] font-semibold text-ink-mute hover:text-ink [&::-webkit-details-marker]:hidden">
        <ChevronRight className="size-3.5 transition-transform group-open:rotate-90" />
        Trích đoạn đã che PII ({excerpts.length})
      </summary>
      <div className="mt-3 space-y-3">
        {excerpts.length > 0 && (
          <ul className="divide-y divide-line">
            {excerpts.map((x) => (
              <li key={x.id} className="flex items-start justify-between gap-3 py-2 text-[13px]">
                <div className="min-w-0">
                  <div className="flex items-center gap-2 text-[11.5px] text-ink-faint">
                    <span className="font-mono">#{x.id}</span>
                    <span>{x.source_field || "—"}</span>
                    <span className={x.revoked_at ? "text-ink-faint" : "font-semibold text-ok"}>
                      {x.revoked_at ? "Đã thu hồi" : "Đang duyệt"}
                    </span>
                  </div>
                  <p className="mt-0.5 whitespace-pre-wrap text-ink-body">{x.redacted_text}</p>
                </div>
                {!x.revoked_at && (
                  <button type="button" className={btnGhost} onClick={() => void revoke(x.id)}>
                    Thu hồi
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
        {revokeError && (
          <p role="alert" className="text-[12.5px] font-semibold text-err">
            {revokeError}
          </p>
        )}
        <form onSubmit={submit} className="space-y-2.5">
          <div className="grid gap-3 md:grid-cols-[180px_minmax(0,1fr)]">
            <label className={labelCls}>
              Trường nguồn
              <input
                className={input}
                value={sourceField}
                onChange={(e) => setSourceField(e.target.value)}
                placeholder="note, question…"
              />
            </label>
            <label className={labelCls}>
              Nội dung đã che thông tin cá nhân
              <textarea
                className={textarea}
                rows={2}
                value={text}
                onChange={(e) => setText(e.target.value)}
                placeholder="Thay email/SĐT bằng [đã che] trước khi lưu…"
              />
            </label>
          </div>
          {error && (
            <p role="alert" className="text-[12.5px] font-semibold text-err">
              {error}
            </p>
          )}
          {ok && (
            <p role="status" className="text-[12.5px] font-semibold text-ok">
              {ok}
            </p>
          )}
          <button type="submit" className={btn} disabled={busy}>
            {busy ? "Đang lưu…" : "Thêm & duyệt trích đoạn"}
          </button>
        </form>
      </div>
    </details>
  );
}

function diffLines(original: string, edited: string): { sign: " " | "-" | "+"; text: string }[] {
  const a = original.split("\n");
  const b = edited.split("\n");
  const dp = Array.from({ length: a.length + 1 }, () => Array<number>(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i -= 1) {
    for (let j = b.length - 1; j >= 0; j -= 1) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const out: { sign: " " | "-" | "+"; text: string }[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      out.push({ sign: " ", text: a[i] });
      i += 1;
      j += 1;
    } else if (j < b.length && (i >= a.length || dp[i][j + 1] >= dp[i + 1][j])) {
      out.push({ sign: "+", text: b[j] });
      j += 1;
    } else {
      out.push({ sign: "-", text: a[i] });
      i += 1;
    }
  }
  return out;
}

function DiffView({ original, edited }: { original: DraftDecision; edited: DraftDecision }) {
  const originalText = JSON.stringify(original, null, 2);
  const editedText = JSON.stringify(edited, null, 2);
  const lines = useMemo(() => diffLines(originalText, editedText), [originalText, editedText]);
  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between gap-2 text-[12px]">
        <span className="font-semibold text-ink-soft">So sánh bản gốc Agent và bản sửa</span>
        <span className="text-ink-faint">− gốc · + sửa</span>
      </div>
      <pre
        aria-label="So sánh bản gốc Agent và bản sửa"
        className="max-h-56 overflow-auto rounded-lg border border-line bg-surface-2 p-2.5 font-mono text-[11.5px] leading-relaxed"
      >
        {lines.map((line, idx) => (
          <div
            key={idx}
            className={
              line.sign === "+"
                ? "bg-[#DCFCE7] text-[#14532D]"
                : line.sign === "-"
                  ? "bg-[#FEE2E2] text-[#7F1D1D]"
                  : "text-ink-soft"
            }
          >
            {line.sign} {line.text}
          </div>
        ))}
      </pre>
    </div>
  );
}

const defaultDecision = (detail: CopilotCaseDetail, latestRun?: CopilotRun | null): DraftDecision => {
  const src: Partial<DraftDecision> = latestRun?.draft ?? detail.latest_run?.draft ?? {};
  return {
    verdict:
      src.verdict ??
      (detail.case.source_kind === "feedback" && detail.case.feedback_kind === "rating"
        ? "triage_only"
        : "unverified"),
    check_as_of_date: src.check_as_of_date || detail.case.check_as_of_date || todayVN(),
    summary: src.summary ?? "",
    proposed_action: src.proposed_action ?? "",
    claims: Array.isArray(src.claims) ? src.claims : [],
    missing_items: Array.isArray(src.missing_items) ? src.missing_items : [],
    policy_violations: Array.isArray(src.policy_violations) ? src.policy_violations : [],
  };
};

interface ConflictRow {
  conflictIds: number[];
  resolveIds: number[];
  reason: string;
}

function ApprovalForm({
  detail,
  latestRun,
  onChanged,
  footerLeft,
}: {
  detail: CopilotCaseDetail;
  latestRun: CopilotRun | null;
  onChanged: () => void;
  footerLeft?: React.ReactNode;
}) {
  const caseId = detail.case.id;
  const approvals = useMemo(() => [...detail.approvals].sort((a, b) => b.id - a.id), [detail.approvals]);
  const latestApproval: CopilotApproval | null = approvals[0] ?? null;
  const { approvalTarget, openApproval } = useCopilot();
  const form = useRef<HTMLFormElement>(null);

  useEffect(() => {
    if (approvalTarget === caseId) {
      form.current?.focus();
      openApproval(null);
    }
  }, [approvalTarget, caseId, openApproval]);

  const draftRun = latestRun?.draft ? latestRun : detail.latest_run;
  const agentOriginal = draftRun?.draft ?? latestApproval?.decision ?? defaultDecision(detail, latestRun);
  const initial = latestApproval?.decision ?? agentOriginal;
  const [verdict, setVerdict] = useState(initial.verdict);
  const [checkDate, setCheckDate] = useState(
    initial.check_as_of_date || detail.case.check_as_of_date || todayVN(),
  );
  const [summary, setSummary] = useState(initial.summary);
  const [proposedAction, setProposedAction] = useState(initial.proposed_action);
  const [missingText, setMissingText] = useState(initial.missing_items.join("\n"));
  const [claimsJson, setClaimsJson] = useState(
    JSON.stringify(
      initial.claims.map((c) => ({
        statement: c.statement,
        evidence_ids: c.evidence_ids,
        locator: c.locator,
      })),
      null,
      2,
    ),
  );
  const [conflicts, setConflicts] = useState<ConflictRow[]>([
    { conflictIds: [], resolveIds: [], reason: "" },
  ]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);

  const { claims, claimsError } = useMemo(() => {
    try {
      const parsed: unknown = JSON.parse(claimsJson || "[]");
      return Array.isArray(parsed)
        ? { claims: parsed as DraftDecision["claims"], claimsError: null }
        : { claims: [], claimsError: "Nhận định (JSON) phải là một mảng." };
    } catch {
      return {
        claims: [],
        claimsError: "Nhận định (JSON) không hợp lệ — dữ liệu đang sửa vẫn được giữ nguyên.",
      };
    }
  }, [claimsJson]);

  const currentDecision: DraftDecision = {
    verdict,
    check_as_of_date: checkDate,
    summary,
    proposed_action: proposedAction,
    claims,
    missing_items: missingText
      .split("\n")
      .map((s) => s.trim())
      .filter(Boolean),
    policy_violations: [],
  };

  const toggleId = (row: number, key: "conflictIds" | "resolveIds", evidenceId: number) => {
    setConflicts((prev) =>
      prev.map((r, i) => {
        if (i !== row) return r;
        const list = r[key];
        return {
          ...r,
          [key]: list.includes(evidenceId)
            ? list.filter((x) => x !== evidenceId)
            : [...list, evidenceId],
        };
      }),
    );
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setOk(null);
    if (claimsError) {
      setError(claimsError);
      return;
    }
    const resolutions: ConflictResolution[] = conflicts
      .filter((r) => r.reason.trim() || r.conflictIds.length || r.resolveIds.length)
      .map((r) => ({
        conflicting_evidence_ids: r.conflictIds,
        resolving_evidence_ids: r.resolveIds,
        reason: r.reason.trim(),
      }));
    const runId = draftRun?.draft ? draftRun.id : null;
    const supersedes = latestApproval?.id;
    setBusy(true);
    try {
      await approveCase(caseId, {
        approval_mode: runId != null ? "ai_assisted" : "manual",
        run_id: runId ?? undefined,
        agent_draft_snapshot: runId != null ? agentOriginal : undefined,
        supersedes_approval_id: supersedes ?? undefined,
        decision: currentDecision,
        conflict_resolutions: resolutions,
      });
      setOk(supersedes ? "Đã tạo đính chính." : "Đã duyệt phiếu.");
      onChanged();
    } catch (err) {
      // Hiện nguyên văn detail 422 của EvidencePolicy và giữ nguyên mọi ô đang sửa.
      setError(errorText(err, "Không duyệt được phiếu."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form
      ref={form}
      tabIndex={-1}
      onSubmit={submit}
      aria-label="Duyệt hoặc đính chính phiếu"
      className="space-y-4 outline-none"
    >
      {latestApproval && (
        <div className="text-[12px] text-ink-mute">
          Đính chính kế thừa bản duyệt <span className="font-mono font-semibold text-ink">#{latestApproval.id}</span>
        </div>
      )}

      <div className="grid gap-3 md:grid-cols-3">
        <label className={labelCls}>
          Kết luận
          <select className={input} value={verdict} onChange={(e) => setVerdict(e.target.value)}>
            {VERDICTS.map((v) => (
              <option key={v} value={v}>
                {VERDICT_LABEL[v]}
              </option>
            ))}
          </select>
        </label>
        <label className={labelCls}>
          Ngày kiểm tra
          <input
            className={input}
            type="date"
            value={checkDate}
            onChange={(e) => setCheckDate(e.target.value)}
          />
        </label>
        <label className={labelCls}>
          Đề xuất xử lý
          <input
            className={input}
            value={proposedAction}
            onChange={(e) => setProposedAction(e.target.value)}
            placeholder="Giữ chờ, bổ sung nguồn…"
          />
        </label>
      </div>

      <label className={labelCls}>
        Tóm tắt kết luận
        <textarea
          className={textarea}
          rows={3}
          value={summary}
          onChange={(e) => setSummary(e.target.value)}
          placeholder="Tóm tắt ngắn gọn căn cứ và kết luận…"
        />
      </label>

      <details className="group border-t border-line pt-3" open={!!claimsError}>
        <summary className="flex cursor-pointer list-none items-center gap-1.5 text-[12.5px] font-semibold text-ink-mute hover:text-ink [&::-webkit-details-marker]:hidden">
          <ChevronRight className="size-3.5 transition-transform group-open:rotate-90" />
          Nâng cao (mục thiếu, JSON nhận định, diff, nguồn trái chiều)
        </summary>
        <div className="mt-3 space-y-4">
          <div className="grid gap-3 md:grid-cols-2">
            <label className={labelCls}>
              Còn thiếu (mỗi dòng một mục)
              <textarea
                className={textarea}
                rows={3}
                value={missingText}
                onChange={(e) => setMissingText(e.target.value)}
              />
            </label>
            <label className={labelCls}>
              Nhận định & liên kết bằng chứng (JSON)
              <textarea
                className={`${textarea} font-mono text-[12px]`}
                rows={3}
                value={claimsJson}
                onChange={(e) => setClaimsJson(e.target.value)}
              />
            </label>
          </div>

          <DiffView original={agentOriginal} edited={currentDecision} />

          <section aria-label="Giải trình xung đột nguồn" className="space-y-2.5 border-t border-line pt-3">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[12.5px] font-semibold text-ink-soft">
                Giải trình nguồn trái chiều
              </span>
              <button
                type="button"
                className={btnGhost}
                onClick={() =>
                  setConflicts((c) => [...c, { conflictIds: [], resolveIds: [], reason: "" }])
                }
              >
                <Plus className="size-3.5" /> Thêm giải trình
              </button>
            </div>
            {conflicts.map((row, index) => (
              <div
                key={index}
                className={index > 0 ? "space-y-2 border-t border-line pt-2.5" : "space-y-2"}
              >
                {detail.evidences.length > 0 && (
                  <div className="grid gap-3 md:grid-cols-2">
                    <div className="space-y-1">
                      <div className="text-[12px] font-semibold text-ink-mute">Nguồn trái chiều</div>
                      {detail.evidences.map((ev) => (
                        <label
                          key={`c-${ev.id}`}
                          className="flex items-start gap-2 text-[12.5px] text-ink-soft"
                        >
                          <input
                            type="checkbox"
                            aria-label={`Nguồn trái chiều #${ev.id}`}
                            checked={row.conflictIds.includes(ev.id)}
                            onChange={() => toggleId(index, "conflictIds", ev.id)}
                          />
                          <span className="truncate">
                            #{ev.id} · {EVIDENCE_KIND_LABEL[ev.evidence_kind] ?? ev.evidence_kind}
                          </span>
                        </label>
                      ))}
                    </div>
                    <div className="space-y-1">
                      <div className="text-[12px] font-semibold text-ink-mute">Nguồn giải quyết</div>
                      {detail.evidences.map((ev) => (
                        <label
                          key={`r-${ev.id}`}
                          className="flex items-start gap-2 text-[12.5px] text-ink-soft"
                        >
                          <input
                            type="checkbox"
                            aria-label={`Nguồn giải quyết #${ev.id}`}
                            checked={row.resolveIds.includes(ev.id)}
                            onChange={() => toggleId(index, "resolveIds", ev.id)}
                          />
                          <span className="truncate">
                            #{ev.id} · {EVIDENCE_KIND_LABEL[ev.evidence_kind] ?? ev.evidence_kind}
                          </span>
                        </label>
                      ))}
                    </div>
                  </div>
                )}
                <label className={labelCls}>
                  Lý do giải trình
                  <textarea
                    className={textarea}
                    rows={2}
                    value={row.reason}
                    onChange={(e) =>
                      setConflicts((prev) =>
                        prev.map((r, i) => (i === index ? { ...r, reason: e.target.value } : r)),
                      )
                    }
                    placeholder="Chỉ nhập khi có nguồn mâu thuẫn…"
                  />
                </label>
                {conflicts.length > 1 && (
                  <div className="flex justify-end">
                    <button
                      type="button"
                      className={btnGhost}
                      onClick={() => setConflicts((prev) => prev.filter((_, i) => i !== index))}
                    >
                      Bỏ
                    </button>
                  </div>
                )}
              </div>
            ))}
          </section>
        </div>
      </details>

      {error && (
        <p role="alert" className="text-[12.5px] font-semibold text-err">
          {error}
        </p>
      )}
      {ok && (
        <p role="status" className="text-[12.5px] font-semibold text-ok">
          {ok}
        </p>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3">
        <div className="flex flex-wrap items-center gap-2">{footerLeft}</div>
        <button type="submit" className={btnPrimary} disabled={busy}>
          <Check className="size-3.5" />{" "}
          {busy ? "Đang lưu…" : latestApproval ? "Tạo đính chính" : "Duyệt phiếu"}
        </button>
      </div>
    </form>
  );
}

function RunEventList({ events }: { events: CopilotRunEvent[] }) {
  if (events.length === 0) return null;
  return (
    <ol className="divide-y divide-line rounded-lg border border-line bg-surface" aria-label="Tiến trình điều tra">
      {events.map((ev, index) => {
        const tool = pickString(ev.data, ["tool_name"]);
        const node = pickString(ev.data, ["node_name", "node"]);
        const source = pickString(ev.data, ["url", "final_url"]);
        const error = pickString(ev.data, ["reason", "error_type", "error_code", "code", "message"]);
        const result = pickString(ev.data, ["verdict", "summary", "status"]);
        const costRaw = ev.data.cost_usd;
        const cost = typeof costRaw === "number" ? costRaw : null;
        return (
          <li key={`${ev.seq ?? index}-${ev.type}`} className="min-w-0 px-3 py-2 text-[12px]">
            <div className="flex items-center justify-between gap-2">
              <span className="font-semibold text-ink">{ev.type}</span>
              <span className="flex shrink-0 items-center gap-2 font-mono text-[11px] text-ink-faint">
                {ev.seq != null && <span>#{ev.seq}</span>}
                {cost != null && <span>{usd(cost)}</span>}
              </span>
            </div>
            <div className="mt-0.5 flex min-w-0 flex-wrap gap-x-3 gap-y-0.5 text-ink-mute">
              {node && <span className="min-w-0 [overflow-wrap:anywhere]">{node}</span>}
              {tool && (
                <span className="min-w-0 [overflow-wrap:anywhere]">
                  <code className="code">{tool}</code>
                </span>
              )}
              {source && <span className="min-w-0 break-all">{source}</span>}
              {result && <span className="min-w-0 max-w-full [overflow-wrap:anywhere]">{result}</span>}
              {error && <span className="min-w-0 font-semibold text-err [overflow-wrap:anywhere]">{error}</span>}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function RunPanel({
  run,
  events,
  streamState,
  error,
  gateReason,
  allowedEngines,
  onStop,
  onResume,
}: {
  run: CopilotRun;
  events: CopilotRunEvent[];
  streamState: string;
  error: string | null;
  gateReason: string | null;
  allowedEngines: EngineMode[];
  onStop: (runId: number) => Promise<void>;
  onResume: (runId: number) => Promise<void>;
}) {
  const [localError, setLocalError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const paused = run.status === "paused_restart";
  const running = run.status === "running";
  const engineAllowed =
    !run.engine_mode ||
    allowedEngines.length === 0 ||
    allowedEngines.includes(run.engine_mode as EngineMode);
  const resumeBlockedReason = paused
    ? gateReason ??
      (!engineAllowed
        ? `Nhánh “${String(run.engine_mode)}” không được phép theo chính sách hiện tại.`
        : null)
    : null;
  const currentNode = latestValue(events, ["node_name", "node"]);
  const currentTool = latestValue(events, ["tool_name"]);

  const act = async (fn: () => Promise<void>, fallback: string) => {
    setLocalError(null);
    setBusy(true);
    try {
      await fn();
    } catch (e) {
      setLocalError(errorText(e, fallback));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section
      aria-label="Tiến trình điều tra"
      className="space-y-2.5 rounded-xl border border-brand-200 bg-brand-50 p-3.5"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[13px] font-bold text-ink">Run #{run.id}</span>
          <Badge
            dot={running ? "bg-brand-500 animate-pulse" : paused ? "bg-st-warning" : "bg-line-2"}
            tone="bg-surface border border-line text-ink-soft"
          >
            {RUN_STATUS_LABEL[run.status] ?? run.status}
          </Badge>
          {run.engine_mode && (
            <span className="font-mono text-[11.5px] text-ink-mute">{run.engine_mode}</span>
          )}
          <span className="font-mono text-[11.5px] text-ink-mute">{usd(run.cost_usd)}</span>
          {currentNode && <span className="text-[12px] text-ink-soft">· {currentNode}</span>}
          {currentTool && <code className="code text-[11.5px] text-ink-mute">{currentTool}</code>}
          {streamState === "reconnecting" && (
            <span className="text-[11.5px] text-ink-faint">· đang nối lại…</span>
          )}
        </div>
        <div className="flex items-center gap-2">
          {running && (
            <button
              type="button"
              className={btnDanger}
              disabled={busy}
              onClick={() => void act(() => onStop(run.id), "Không dừng được run.")}
            >
              <Square className="size-3.5" /> Dừng
            </button>
          )}
          {paused && (
            <button
              type="button"
              className={btnPrimary}
              disabled={busy || !!resumeBlockedReason}
              onClick={() => void act(() => onResume(run.id), "Không tiếp tục được run.")}
            >
              <Play className="size-3.5" /> Tiếp tục
            </button>
          )}
        </div>
      </div>

      {paused && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-lg border border-warn-line bg-warn-bg px-3 py-2 text-[12.5px] text-warn-title"
        >
          <AlertTriangle className="mt-0.5 size-4 shrink-0" />
          <div>
            <p className="font-semibold">
              Backend hoặc PC đã khởi động lại — run đang tạm dừng.
            </p>
            {run.last_call_uncertain && (
              <p>Lượt gọi đang dở lúc tắt máy đã giữ bảo thủ 100% khoản đặt giữ.</p>
            )}
            {resumeBlockedReason && <p className="font-semibold">{resumeBlockedReason}</p>}
          </div>
        </div>
      )}

      <RunEventList events={events} />
      {error && (
        <p role="alert" className="text-[12.5px] font-semibold text-err">
          {error}
        </p>
      )}
      {localError && (
        <p role="alert" className="text-[12.5px] font-semibold text-err">
          {localError}
        </p>
      )}
    </section>
  );
}

type CopilotCaseList = ReturnType<typeof useCopilot>["cases"][number];

function CasesList({
  cases,
  selectedId,
  onSelect,
}: {
  cases: CopilotCaseList[];
  selectedId: number | null;
  onSelect: (id: number) => void;
}) {
  const [query, setQuery] = useState("");
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return cases;
    return cases.filter((c) =>
      `${c.id} ${c.target_doc_id ?? ""} ${c.target_provision_ref ?? ""}`.toLowerCase().includes(q),
    );
  }, [cases, query]);

  return (
    <aside className="xl:border-r xl:border-line xl:pr-3" aria-label="Danh sách hồ sơ">
      <div className="relative mb-2">
        <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-ink-faint" />
        <input
          type="search"
          aria-label="Tìm hồ sơ"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Tìm số hiệu, điều khoản…"
          className="h-8 w-full rounded-lg border border-line bg-surface pl-8 pr-2.5 text-[12.5px] text-ink outline-none focus:border-brand-500"
        />
      </div>
      <div className="max-h-[70vh] space-y-0.5 overflow-y-auto">
        {filtered.map((c) => {
          const active = c.id === selectedId;
          return (
            <button
              key={c.id}
              type="button"
              onClick={() => onSelect(c.id)}
              aria-current={active ? "true" : undefined}
              className={`block w-full rounded-lg px-2.5 py-2 text-left transition-colors ${
                active ? "bg-brand-50" : "hover:bg-surface-2"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono text-[11.5px] text-ink-faint">#{c.id}</span>
                <StatusDot status={c.status} />
              </div>
              <div className="mt-0.5 truncate text-[13px] font-semibold text-ink">
                {c.target_doc_id ?? `Hồ sơ #${c.id}`}
              </div>
              <div className="mt-0.5 flex items-center justify-between gap-2 text-[11.5px] text-ink-mute">
                <span className="truncate">
                  {c.target_provision_ref || SOURCE_LABEL[c.source_kind] || c.source_kind}
                </span>
                {c.due_at && <span className="shrink-0 text-ink-faint">{shortDate(c.due_at)}</span>}
              </div>
            </button>
          );
        })}
        {filtered.length === 0 && (
          <p className="px-3 py-6 text-center text-[12.5px] text-ink-faint">Không có hồ sơ phù hợp.</p>
        )}
      </div>
    </aside>
  );
}

export function CasesPage() {
  const {
    budget,
    budgetError,
    runGate,
    cases,
    casesError,
    refreshCases,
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
    approvalTarget,
  } = useCopilot();

  const [activeTab, setActiveTab] = useState<CaseDetailTab>("overview");
  const [showAddEvidence, setShowAddEvidence] = useState(false);
  const [engineChoice, setEngineChoice] = useState<EngineMode | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionOk, setActionOk] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [syncBusy, setSyncBusy] = useState(false);
  const [syncError, setSyncError] = useState<string | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const [closeFeedbackError, setCloseFeedbackError] = useState<string | null>(null);
  const [closeCaseError, setCloseCaseError] = useState<string | null>(null);
  const [actionBusy, setActionBusy] = useState(false);

  const policy = budget?.engine_policy;
  const allowedEngines: EngineMode[] = policy?.status === "accepted" ? policy.allowed_engines : [];
  const defaultEngine = policy?.status === "accepted" ? policy.default_engine : null;

  useEffect(() => {
    setEngineChoice((current) => {
      if (current && allowedEngines.includes(current)) return current;
      return defaultEngine ?? null;
    });
  }, [allowedEngines, defaultEngine]);

  useEffect(() => {
    setActionError(null);
    setActionOk(null);
    setCloseFeedbackError(null);
    setCloseCaseError(null);
    setShowAddEvidence(false);
    setActiveTab("overview");
  }, [selectedCaseId]);

  useEffect(() => {
    if (approvalTarget != null && approvalTarget === selectedCaseId) {
      setActiveTab("approve");
    }
  }, [approvalTarget, selectedCaseId]);

  const detail = caseDetail && caseDetail.case.id === selectedCaseId ? caseDetail : null;
  const caseInfo = detail?.case ?? cases.find((c) => c.id === selectedCaseId) ?? null;
  const activeForCase =
    activeRun && detail && (activeRun.case_id === detail.case.id || activeRun.case_id == null)
      ? activeRun
      : null;
  const displayRun: CopilotRun | null = detail ? activeForCase ?? detail.latest_run : null;
  const otherActiveRun =
    activeRun &&
    activeRun.status === "running" &&
    activeRun.case_id != null &&
    activeRun.case_id !== selectedCaseId
      ? activeRun
      : null;
  const caseGate = caseInfo?.closed_at || caseInfo?.status === "closed" ? "Hồ sơ đã đóng." : runGate;
  const startBlockedReason =
    caseGate ??
    (otherActiveRun
      ? `Hồ sơ #${otherActiveRun.case_id} đang chạy — hãy dừng hoặc chờ hoàn tất.`
      : null) ??
    (displayRun && (displayRun.status === "running" || displayRun.status === "paused_restart")
      ? `Run #${displayRun.id} đang ${displayRun.status === "running" ? "chạy" : "tạm dừng"}.`
      : null) ??
    (policy?.status !== "accepted" ? "Chính sách điều tra chưa ở trạng thái accepted." : null) ??
    (allowedEngines.length === 0 ? "Không có nhánh điều tra được phép." : null);
  const engineToRun =
    engineChoice && allowedEngines.includes(engineChoice) ? engineChoice : defaultEngine;

  const onStart = async () => {
    if (!detail) return;
    setActionError(null);
    setActionOk(null);
    if (!engineToRun) {
      setActionError("Chưa chọn được nhánh điều tra hợp lệ theo chính sách.");
      return;
    }
    setStarting(true);
    try {
      const run = await startInvestigation(detail.case.id, engineToRun);
      setActiveTab("overview");
      setActionOk(`Đã khởi chạy bằng nhánh ${String(run.engine_mode ?? engineToRun)}.`);
    } catch (err) {
      setActionError(errorText(err, "Không khởi chạy được điều tra."));
    } finally {
      setStarting(false);
    }
  };

  const onSync = async () => {
    setSyncBusy(true);
    setSyncError(null);
    try {
      await syncSchedule();
      refreshCases();
    } catch (err) {
      setSyncError(errorText(err, "Không đồng bộ được lịch."));
    } finally {
      setSyncBusy(false);
    }
  };

  const onExport = async () => {
    setExportError(null);
    try {
      const blob = await downloadExportCsv();
      if (typeof URL.createObjectURL === "function") {
        const href = URL.createObjectURL(blob);
        const anchor = document.createElement("a");
        anchor.href = href;
        anchor.download = "copilot-report.csv";
        anchor.click();
        URL.revokeObjectURL(href);
      }
    } catch (err) {
      setExportError(errorText(err, "Không xuất được CSV."));
    }
  };

  const onCloseFeedback = async () => {
    if (!detail) return;
    const kind = detail.case.feedback_kind;
    const id = detail.case.feedback_id;
    if (!kind || id == null) {
      setCloseFeedbackError("Hồ sơ không gắn phản hồi để đóng.");
      return;
    }
    setCloseFeedbackError(null);
    setActionBusy(true);
    try {
      await closeFeedback(kind, id, { linked_case_id: detail.case.id });
      refreshCase();
      refreshCases();
    } catch (err) {
      setCloseFeedbackError(errorText(err, "Không đóng được phản hồi."));
    } finally {
      setActionBusy(false);
    }
  };

  const onCloseCase = async () => {
    if (!detail) return;
    setCloseCaseError(null);
    setActionBusy(true);
    try {
      await closeCase(detail.case.id);
      refreshCase();
      refreshCases();
    } catch (err) {
      setCloseCaseError(errorText(err, "Không đóng được hồ sơ."));
    } finally {
      setActionBusy(false);
    }
  };

  const latestApproval = detail?.approvals.length
    ? [...detail.approvals].sort((a, b) => b.id - a.id)[0]
    : null;
  const finalDecision: DraftDecision | null =
    latestApproval?.decision ?? displayRun?.draft ?? detail?.latest_run?.draft ?? null;
  const feedbackClosed = !!detail?.feedback_resolution;
  const detailTitle = detail
    ? detail.feedback?.note ||
      detail.feedback?.address ||
      (detail.case.target_doc_id
        ? `${detail.case.target_doc_id}${detail.case.target_provision_ref ? ` · ${detail.case.target_provision_ref}` : ""}`
        : `Hồ sơ #${detail.case.id}`)
    : "";
  const detailSubtitle = detail?.feedback?.address || detail?.feedback?.reason || null;
  const missingItems = finalDecision?.missing_items ?? [];
  const policyBlockedMessage =
    policy?.status === "pending"
      ? "Chính sách điều tra đang pending — tạm khóa điều tra AI, vẫn thao tác thủ công."
      : policy?.status === "manual_only"
        ? "Chính sách điều tra ở chế độ manual_only — chỉ xử lý thủ công."
        : null;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-baseline gap-2.5">
          <FolderKanban className="size-4 self-center text-brand-600" />
          <h1 className="text-[17px] font-bold tracking-tight text-ink">Hồ sơ rà soát</h1>
          <span className="text-[12.5px] text-ink-faint">{cases.length} hồ sơ</span>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <button type="button" className={btnGhost} disabled={syncBusy} onClick={() => void onSync()}>
            <History className="size-3.5" /> {syncBusy ? "Đang đồng bộ…" : "Đồng bộ lịch"}
          </button>
          <button type="button" className={btnGhost} onClick={() => void onExport()}>
            <Download className="size-3.5" /> Xuất CSV
          </button>
          <button type="button" className={btn} onClick={() => refreshCases()}>
            <RefreshCw className="size-3.5" /> Tải lại
          </button>
        </div>
      </div>

      {syncError && <p role="alert" className="text-[12.5px] font-semibold text-err">{syncError}</p>}
      {exportError && <p role="alert" className="text-[12.5px] font-semibold text-err">{exportError}</p>}
      {casesError && <p role="alert" className="text-[12.5px] font-semibold text-err">{casesError}</p>}
      {policyBlockedMessage && (
        <p role="status" className="rounded-lg border border-warn-line bg-warn-bg px-3 py-2 text-[12.5px] text-warn-title">
          {policyBlockedMessage}
        </p>
      )}
      {budget && runGate && policy?.status === "accepted" && (
        <p role="status" className="rounded-lg border border-warn-line bg-warn-bg px-3 py-2 text-[12.5px] text-warn-title">
          {runGate}
        </p>
      )}
      {budgetError && <p role="status" className="text-[12.5px] text-warn-title">{budgetError}</p>}

      <div className="grid items-start gap-5 xl:grid-cols-[260px_minmax(0,1fr)]">
        <CasesList cases={cases} selectedId={selectedCaseId} onSelect={selectCase} />

        <div className="min-w-0">
          {detailLoading && !detail && (
            <p className="py-8 text-center text-[13px] text-ink-mute">Đang tải chi tiết hồ sơ…</p>
          )}
          {detailError && (
            <p role="alert" className="text-[13px] font-semibold text-err">
              {detailError}
            </p>
          )}

          {detail && caseInfo && (
            <article className="overflow-hidden rounded-xl border border-line bg-surface">
              {/* Header + 3 Tabs */}
              <header className="border-b border-line px-5 pt-5">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2.5">
                      <span className="font-mono text-[12px] font-semibold text-ink-faint">
                        #{detail.case.id}
                      </span>
                      <StatusDot status={detail.case.status} />
                      <span className="text-[12px] text-ink-faint">
                        {SOURCE_LABEL[detail.case.source_kind] ?? detail.case.source_kind}
                      </span>
                    </div>
                    <h2 className="mt-1 text-[19px] font-bold tracking-tight text-ink">
                      {detailTitle}
                    </h2>
                    {detailSubtitle && detailSubtitle !== detailTitle && (
                      <p className="mt-0.5 text-[13px] text-ink-mute">{detailSubtitle}</p>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    {allowedEngines.length > 1 ? (
                      <select
                        aria-label="Nhánh điều tra"
                        className="h-8 rounded-lg border border-line-2 bg-surface px-2 text-[12.5px] font-medium text-ink outline-none focus:border-brand-500 disabled:opacity-50"
                        value={engineChoice ?? ""}
                        disabled={!!startBlockedReason}
                        onChange={(e) => setEngineChoice(e.target.value as EngineMode)}
                      >
                        {allowedEngines.map((m) => (
                          <option key={m} value={m}>
                            {m}
                          </option>
                        ))}
                      </select>
                    ) : (
                      allowedEngines.length === 1 && (
                        <span
                          aria-label="Nhánh được phép"
                          className="font-mono text-[11.5px] text-ink-faint"
                        >
                          {allowedEngines[0]}
                        </span>
                      )
                    )}
                    <button
                      type="button"
                      className={btnPrimary}
                      disabled={starting || !!startBlockedReason}
                      aria-disabled={!!startBlockedReason}
                      onClick={() => void onStart()}
                    >
                      <Play className="size-3.5" />{" "}
                      {starting ? "Đang chạy…" : detail.latest_run ? "Điều tra lại" : "Điều tra"}
                    </button>
                  </div>
                </div>

                {(startBlockedReason || actionError || actionOk) && (
                  <div className="mt-2 space-y-1 text-[12.5px]">
                    {startBlockedReason && (
                      <p role="status" className="font-medium text-warn-title">
                        {startBlockedReason}
                      </p>
                    )}
                    {actionError && (
                      <p role="alert" className="font-semibold text-err">
                        {actionError}
                      </p>
                    )}
                    {actionOk && (
                      <p role="status" className="font-semibold text-ok">
                        {actionOk}
                      </p>
                    )}
                  </div>
                )}

                <nav
                  role="tablist"
                  aria-label="Mục chi tiết hồ sơ"
                  className="-mb-px mt-4 flex items-center gap-5"
                >
                  <button
                    type="button"
                    role="tab"
                    aria-selected={activeTab === "overview"}
                    onClick={() => setActiveTab("overview")}
                    className={`border-b-2 py-2.5 text-[13px] font-semibold transition-colors ${
                      activeTab === "overview"
                        ? "border-brand-700 text-brand-700"
                        : "border-transparent text-ink-mute hover:text-ink"
                    }`}
                  >
                    Tổng quan
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={activeTab === "evidence"}
                    onClick={() => setActiveTab("evidence")}
                    className={`inline-flex items-center gap-1.5 border-b-2 py-2.5 text-[13px] font-semibold transition-colors ${
                      activeTab === "evidence"
                        ? "border-brand-700 text-brand-700"
                        : "border-transparent text-ink-mute hover:text-ink"
                    }`}
                  >
                    Bằng chứng
                    <span className="rounded-full bg-surface-2 px-1.5 py-0.5 font-mono text-[11px] text-ink-soft">
                      {detail.evidences.length}
                    </span>
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={activeTab === "approve"}
                    onClick={() => setActiveTab("approve")}
                    className={`inline-flex items-center gap-1.5 border-b-2 py-2.5 text-[13px] font-semibold transition-colors ${
                      activeTab === "approve"
                        ? "border-brand-700 text-brand-700"
                        : "border-transparent text-ink-mute hover:text-ink"
                    }`}
                  >
                    Phê duyệt
                    {detail.approvals.length > 0 && (
                      <span className="rounded-full bg-surface-2 px-1.5 py-0.5 font-mono text-[11px] text-ok">
                        {detail.approvals.length}
                      </span>
                    )}
                  </button>
                </nav>
              </header>

              {/* Tab Body */}
              <div className="p-5">
                {activeTab === "overview" && (
                  <div className="space-y-5">
                    <dl className="flex flex-wrap gap-x-8 gap-y-3 border-b border-line pb-4 text-[13px]">
                      {detail.case.target_doc_id && (
                        <div>
                          <dt className="text-[11.5px] text-ink-faint">Văn bản</dt>
                          <dd className="font-mono font-semibold text-ink">
                            {detail.case.target_doc_id}
                          </dd>
                        </div>
                      )}
                      <div>
                        <dt className="text-[11.5px] text-ink-faint">Phạm vi</dt>
                        <dd className="font-semibold text-ink">
                          {detail.case.target_scope_level
                            ? SCOPE_LABEL[detail.case.target_scope_level] ??
                              detail.case.target_scope_level
                            : "—"}
                          {detail.case.target_provision_ref
                            ? ` · ${detail.case.target_provision_ref}`
                            : ""}
                        </dd>
                      </div>
                      <div>
                        <dt className="text-[11.5px] text-ink-faint">Ngày kiểm tra</dt>
                        <dd className="font-semibold text-ink">
                          {shortDate(detail.case.check_as_of_date)}
                        </dd>
                      </div>
                      {detail.case.due_at && (
                        <div>
                          <dt className="text-[11.5px] text-ink-faint">Hạn xử lý</dt>
                          <dd className="font-semibold text-ink">{shortDate(detail.case.due_at)}</dd>
                        </div>
                      )}
                      {detail.case.source_kind === "feedback" && (
                        <div>
                          <dt className="text-[11.5px] text-ink-faint">Phản hồi</dt>
                          <dd className="font-semibold text-ink">
                            {detail.case.feedback_kind ?? "?"} #{detail.case.feedback_id ?? "?"}{" "}
                            {feedbackClosed ? "· đã đóng" : "· đang mở"}
                          </dd>
                        </div>
                      )}
                      {detail.case.closed_at && (
                        <div>
                          <dt className="text-[11.5px] text-ink-faint">Đóng lúc</dt>
                          <dd className="font-semibold text-ink">{when(detail.case.closed_at)}</dd>
                        </div>
                      )}
                    </dl>

                    {displayRun && (
                      <RunPanel
                        run={displayRun}
                        events={activeRun?.id === displayRun.id ? runEvents : []}
                        streamState={activeRun?.id === displayRun.id ? streamState : "idle"}
                        error={activeRun?.id === displayRun.id ? runError : null}
                        gateReason={caseGate}
                        allowedEngines={allowedEngines}
                        onStop={stopInvestigation}
                        onResume={resumeInvestigation}
                      />
                    )}

                    {finalDecision ? (
                      <section className="space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2 text-[12.5px]">
                            <span className="font-bold text-ink">
                              {detail.approvals.length > 0 ? "Kết luận đã duyệt" : "Đề xuất"}
                            </span>
                            <span className="font-semibold text-ok">
                              · {VERDICT_LABEL[finalDecision.verdict] ?? finalDecision.verdict}
                            </span>
                          </div>
                          <button
                            type="button"
                            className={btnGhost}
                            onClick={() => setActiveTab("approve")}
                          >
                            {detail.approvals.length > 0 ? "Đính chính" : "Mở phê duyệt"}
                          </button>
                        </div>
                        {finalDecision.summary && (
                          <p className="whitespace-pre-wrap text-[13.5px] leading-relaxed text-ink-body">
                            {finalDecision.summary}
                          </p>
                        )}
                        {finalDecision.proposed_action && (
                          <p className="text-[13px] text-ink-mute">
                            Đề xuất xử lý:{" "}
                            <span className="font-semibold text-ink">
                              {finalDecision.proposed_action}
                            </span>
                          </p>
                        )}
                        {finalDecision.claims.length > 0 && (
                          <ul className="list-disc space-y-1 pl-5 text-[13px] text-ink-soft">
                            {finalDecision.claims.map((c, i) => (
                              <li key={i}>
                                {c.statement || "Nhận định"} —{" "}
                                {c.evidence_ids.length
                                  ? c.evidence_ids.map((id) => `#${id}`).join(", ")
                                  : "chưa gắn nguồn"}
                                {c.locator ? ` · ${c.locator}` : ""}
                              </li>
                            ))}
                          </ul>
                        )}
                      </section>
                    ) : (
                      !displayRun && (
                        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-surface-2 px-4 py-3 text-[13px] text-ink-mute">
                          <span>Chưa có kết quả điều tra.</span>
                          <div className="flex items-center gap-2">
                            <button
                              type="button"
                              className={btn}
                              onClick={() => {
                                setActiveTab("evidence");
                                setShowAddEvidence(true);
                              }}
                            >
                              + Thêm bằng chứng
                            </button>
                            <button
                              type="button"
                              className={btn}
                              onClick={() => setActiveTab("approve")}
                            >
                              Duyệt thủ công
                            </button>
                          </div>
                        </div>
                      )
                    )}

                    {missingItems.length > 0 && (
                      <div className="flex items-start gap-2 rounded-lg border border-warn-line bg-warn-bg px-3.5 py-2.5 text-[13px] text-warn-title">
                        <ShieldAlert className="mt-0.5 size-4 shrink-0" />
                        <div>
                          <span className="font-semibold">Còn thiếu: </span>
                          {missingItems.join("; ")}
                        </div>
                      </div>
                    )}
                  </div>
                )}

                {activeTab === "evidence" && (
                  <div className="space-y-4">
                    <div className="flex items-center justify-between gap-2">
                      <h3 className="text-[13.5px] font-bold text-ink">
                        Nguồn đã thu thập ({detail.evidences.length})
                      </h3>
                      <button
                        type="button"
                        className={showAddEvidence ? btnGhost : btn}
                        onClick={() => setShowAddEvidence((v) => !v)}
                      >
                        {showAddEvidence ? (
                          <>
                            <X className="size-3.5" /> Ẩn biểu mẫu
                          </>
                        ) : (
                          <>
                            <Plus className="size-3.5" /> Thêm nguồn
                          </>
                        )}
                      </button>
                    </div>

                    {showAddEvidence && (
                      <EvidenceForm
                        caseId={detail.case.id}
                        defaultTargetDoc={detail.case.target_doc_id ?? ""}
                        onAdded={() => {
                          refreshCase();
                          refreshCases();
                        }}
                        onCancel={() => setShowAddEvidence(false)}
                      />
                    )}

                    {detail.evidences.length === 0 ? (
                      !showAddEvidence && (
                        <div className="flex items-center justify-between gap-3 rounded-lg bg-surface-2 px-4 py-3 text-[13px] text-ink-mute">
                          <span>Chưa có bằng chứng.</span>
                          <button
                            type="button"
                            className={btn}
                            onClick={() => setShowAddEvidence(true)}
                          >
                            <Plus className="size-3.5" /> Thêm nguồn
                          </button>
                        </div>
                      )
                    ) : (
                      <div>
                        {detail.evidences.map((ev) => (
                          <EvidenceRow key={ev.id} ev={ev} />
                        ))}
                      </div>
                    )}

                    <ExcerptsEditor
                      caseId={detail.case.id}
                      excerpts={detail.excerpts}
                      onChanged={refreshCase}
                    />
                  </div>
                )}

                {activeTab === "approve" && (
                  <div className="space-y-3">
                    <ApprovalForm
                      key={`${detail.case.id}:${detail.approvals.length}:${displayRun?.id}:${displayRun?.status}`}
                      detail={detail}
                      latestRun={displayRun}
                      onChanged={() => {
                        refreshCase();
                        refreshCases();
                      }}
                      footerLeft={
                        <>
                          {detail.case.source_kind === "feedback" &&
                            detail.case.feedback_kind &&
                            detail.case.feedback_id != null && (
                              <button
                                type="button"
                                className={btn}
                                disabled={actionBusy || feedbackClosed}
                                onClick={() => void onCloseFeedback()}
                              >
                                <CheckCircle2 className="size-3.5" />{" "}
                                {feedbackClosed ? "Phản hồi đã đóng" : "Đóng phản hồi"}
                              </button>
                            )}
                          <button
                            type="button"
                            className={btnGhost}
                            disabled={actionBusy || !!detail.case.closed_at}
                            onClick={() => void onCloseCase()}
                          >
                            {detail.case.closed_at ? "Hồ sơ đã đóng" : "Đóng hồ sơ"}
                          </button>
                        </>
                      }
                    />
                    {closeFeedbackError && (
                      <p role="alert" className="text-[12.5px] font-semibold text-err">
                        {closeFeedbackError}
                      </p>
                    )}
                    {closeCaseError && (
                      <p role="alert" className="text-[12.5px] font-semibold text-err">
                        {closeCaseError}
                      </p>
                    )}
                  </div>
                )}
              </div>
            </article>
          )}
        </div>
      </div>
    </div>
  );
}
