import { useEffect, useMemo, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Download,
  FileText,
  FolderKanban,
  History,
  Play,
  Plus,
  RefreshCw,
  ShieldAlert,
  Square,
  Trash2,
  Upload,
} from "lucide-react";
import { Badge } from "../components/table";
import { ApiError } from "../lib/api";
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
  "h-9 px-3 rounded-xl bg-surface-2 border-[1.5px] border-line-3 text-[13.5px] text-ink outline-none focus:border-brand-400";
const textarea =
  "w-full rounded-xl bg-surface-2 border-[1.5px] border-line-3 px-3 py-2 text-[13.5px] text-ink outline-none focus:border-brand-400";
const btn =
  "inline-flex h-8 items-center justify-center gap-1.5 rounded-xl border-[1.5px] border-line-3 bg-surface px-3 text-[13px] font-semibold text-ink-mute shadow-[var(--shadow-xs)] hover:border-brand-400 hover:text-ink transition-colors disabled:opacity-50 disabled:cursor-not-allowed";
const btnPrimary =
  "inline-flex h-8 items-center justify-center gap-1.5 rounded-xl border-[1.5px] border-brand-700 bg-brand-700 px-3 text-[13px] font-semibold text-white shadow-[var(--shadow-xs)] hover:bg-brand-600 hover:border-brand-600 transition-colors disabled:opacity-50 disabled:cursor-not-allowed";
const btnDanger =
  "inline-flex h-8 items-center justify-center gap-1.5 rounded-xl border-[1.5px] border-err bg-err-bg px-3 text-[13px] font-semibold text-err transition-colors disabled:opacity-50 disabled:cursor-not-allowed";
const card = "rounded-xl border-[1.5px] border-line bg-surface shadow-[var(--shadow-sm)]";
const labelCls = "flex flex-col gap-1 text-[12.5px] font-semibold text-ink-soft";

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

const SOURCE_STATUS_TONE: Record<string, string> = {
  open: "bg-surface-2 border border-line text-ink-mute",
  unverified: "bg-warn-bg border border-warn-line text-warn-title",
  ready_for_review: "bg-brand-50 border border-brand-200 text-brand-600",
  approved: "bg-surface-2 border border-line text-ok",
  closed: "bg-surface-2 border border-line text-ink-faint",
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
  verified_no_change: "Đã xác minh: không thay đổi",
  verified_changed: "Đã xác minh: có thay đổi",
  unverified: "Chưa xác minh",
  triage_only: "Chỉ phân loại sơ bộ",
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

function CaseStatusBadge({ status }: { status: string }) {
  return (
    <Badge dot={status === "approved" ? "bg-ok" : status === "unverified" ? "bg-st-warning" : "bg-brand-500"}
      tone={SOURCE_STATUS_TONE[status] ?? SOURCE_STATUS_TONE.open}>
      {STATUS_LABEL[status] ?? status}
    </Badge>
  );
}

function factSummary(f: EvidenceFact) {
  const target = f.target_doc_id != null && f.target_doc_id !== "" ? String(f.target_doc_id) : "—";
  const scope = f.target_scope_level ? SCOPE_LABEL[f.target_scope_level] ?? f.target_scope_level : "—";
  return [
    `Đối tượng: ${target}`,
    `Phạm vi: ${scope}${f.target_provision_ref ? ` · ${f.target_provision_ref}` : ""}`,
    `Tác động: ${f.effect ? EFFECT_LABEL[f.effect] ?? f.effect : "—"}`,
    `Hiệu lực: ${shortDate(f.effective_on)} · Lịch sử tới: ${shortDate(f.history_through)}`,
    `Vị trí: ${f.locator || "—"}`,
  ];
}

function EvidenceCard({ ev }: { ev: CopilotEvidence }) {
  return (
    <article className="rounded-xl border border-line bg-surface-2 p-3 text-[13px]">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge dot="bg-brand-500" tone="bg-surface border border-line text-ink-soft">
            {EVIDENCE_KIND_LABEL[ev.evidence_kind] ?? ev.evidence_kind}
          </Badge>
          <span className="text-[12px] text-ink-mute">
            {ev.source_origin === "admin_manual" ? "Admin bổ sung" : ev.source_origin === "fetcher" ? "Copilot thu thập" : ev.source_origin || "Nguồn"}
          </span>
        </div>
        <span className="font-mono text-[11px] text-ink-faint">#{ev.id}</span>
      </div>
      {(ev.url || ev.final_url) && (
        <p className="mt-1.5 break-all font-mono text-[12px] text-brand-600">{ev.final_url || ev.url}</p>
      )}
      <dl className="mt-1.5 grid grid-cols-2 gap-x-3 gap-y-1 text-[12px] text-ink-mute sm:grid-cols-4">
        <div><dt className="inline">Truy cập: </dt><dd className="inline">{when(ev.accessed_at)}</dd></div>
        <div><dt className="inline">HTTP: </dt><dd className="inline">{ev.http_status ?? "—"}</dd></div>
        <div><dt className="inline">SHA-256: </dt><dd className="inline font-mono">{ev.sha256 ? ev.sha256.slice(0, 12) : "—"}</dd></div>
        <div><dt className="inline">Dung lượng: </dt><dd className="inline">{ev.byte_length != null ? `${ev.byte_length} B` : "—"}</dd></div>
      </dl>
      {ev.excerpt_text && (
        <blockquote className="mt-2 whitespace-pre-wrap rounded-lg border border-line bg-surface px-3 py-2 text-[13px] text-ink-body">
          {ev.excerpt_text}
        </blockquote>
      )}
      {ev.facts.length > 0 ? (
        <ul className="mt-2 space-y-1.5">
          {ev.facts.map((f, i) => (
            <li key={i} className="rounded-lg border border-line bg-surface px-3 py-2 text-[12.5px] text-ink-soft">
              {factSummary(f).map((line) => <div key={line}>{line}</div>)}
            </li>
          ))}
        </ul>
      ) : (
        <p className="mt-2 text-[12px] text-ink-faint">Chưa có dữ kiện đối chiếu — nguồn chưa tự đủ căn cứ.</p>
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
}: {
  caseId: number;
  defaultTargetDoc: string;
  onAdded: () => void;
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

  const patchFact = (index: number, patch: Partial<FactDraft>) => {
    setFacts((prev) => prev.map((f, i) => (i === index ? { ...f, ...patch } : f)));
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
      setOk("Đã lưu nguồn thủ công. Hồ sơ không tự chuyển sang đủ căn cứ.");
      setUrl("");
      setExcerpt("");
      setFile(null);
      setFacts([blankFact(defaultTargetDoc)]);
      onAdded();
    } catch (err) {
      // Giữ nguyên toàn bộ dữ liệu đang nhập khi lỗi nghiệp vụ 422.
      setError(errorText(err, "Không lưu được nguồn thủ công."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} aria-label="Bổ sung nguồn thủ công" className="space-y-3 rounded-xl border border-line bg-paper p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-[13px] font-bold text-ink">Bổ sung nguồn thủ công</h4>
        <button type="button" className={btn} onClick={() => setFacts((f) => [...f, blankFact(defaultTargetDoc)])}>
          <Plus className="size-3.5" /> Thêm điều khoản / dữ kiện
        </button>
      </div>
      <div className="grid gap-2 md:grid-cols-2">
        <label className={labelCls}>
          URL nguồn chính thức
          <input className={input} type="url" value={url} onChange={(e) => setUrl(e.target.value)}
            placeholder="https://vbpl.vn/…" required />
        </label>
        <label className={labelCls}>
          Ngày truy cập
          <input className={input} type="date" value={accessedAt} onChange={(e) => setAccessedAt(e.target.value)} required />
        </label>
        <label className={labelCls}>
          Loại bằng chứng
          <select className={input} value={kind} onChange={(e) => setKind(e.target.value)}>
            {EVIDENCE_KINDS.map((k) => <option key={k} value={k}>{EVIDENCE_KIND_LABEL[k]}</option>)}
          </select>
        </label>
        <label className={labelCls}>
          Tệp nguồn (tuỳ chọn)
          <input className={input} type="file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </label>
      </div>
      <label className={labelCls}>
        Trích đoạn đối chiếu
        <textarea className={textarea} rows={2} value={excerpt} onChange={(e) => setExcerpt(e.target.value)}
          placeholder="Dán nguyên văn đoạn nguồn đã đối chiếu…" />
      </label>
      <div className="space-y-2">
        <p className="text-[12.5px] font-semibold text-ink-soft">
          Dữ kiện đối chiếu (§3.1) — một nguồn có thể có nhiều điều khoản
        </p>
        {facts.map((f, index) => (
          <fieldset key={index} className="rounded-xl border border-line-2 bg-surface p-2.5">
            <legend className="px-1 text-[12px] font-bold text-ink-mute">Dữ kiện #{index + 1}</legend>
            <div className="grid gap-2 md:grid-cols-3">
              <label className={labelCls}>
                Văn bản chịu tác động (doc_id / số hiệu)
                <input className={input} value={f.targetDoc} onChange={(e) => patchFact(index, { targetDoc: e.target.value })}
                  placeholder="168/2024/NĐ-CP hoặc doc_id" />
              </label>
              <label className={labelCls}>
                Cấp phạm vi
                <select className={input} value={f.scope} onChange={(e) => patchFact(index, { scope: e.target.value })}>
                  {SCOPES.map((s) => <option key={s} value={s}>{SCOPE_LABEL[s]}</option>)}
                </select>
              </label>
              <label className={labelCls}>
                Điều / khoản / điểm / phụ lục
                <input className={input} value={f.provision} onChange={(e) => patchFact(index, { provision: e.target.value })}
                  placeholder="Điều 7 Khoản 2" />
              </label>
              <label className={labelCls}>
                Vị trí trong nguồn (locator)
                <input className={input} value={f.locator} onChange={(e) => patchFact(index, { locator: e.target.value })}
                  placeholder="Trang 2, mục 3" />
              </label>
              <label className={labelCls}>
                Tác động
                <select className={input} value={f.effect} onChange={(e) => patchFact(index, { effect: e.target.value })}>
                  {EFFECTS.map((e) => <option key={e} value={e}>{EFFECT_LABEL[e]}</option>)}
                </select>
              </label>
              <div className="grid grid-cols-2 gap-2">
                <label className={labelCls}>
                  Ngày có hiệu lực
                  <input className={input} type="date" value={f.effectiveOn}
                    onChange={(e) => patchFact(index, { effectiveOn: e.target.value })} />
                </label>
                <label className={labelCls}>
                  Lịch sử xác minh tới
                  <input className={input} type="date" value={f.historyThrough}
                    onChange={(e) => patchFact(index, { historyThrough: e.target.value })} />
                </label>
              </div>
            </div>
            {facts.length > 1 && (
              <div className="mt-2 flex justify-end">
                <button type="button" className={btn} onClick={() => setFacts((prev) => prev.filter((_, i) => i !== index))}>
                  <Trash2 className="size-3.5" /> Bỏ dữ kiện
                </button>
              </div>
            )}
          </fieldset>
        ))}
      </div>
      {error && <p role="alert" className="text-[13px] font-semibold text-err">{error}</p>}
      {ok && <p role="status" className="text-[13px] font-semibold text-ok">{ok}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <button type="submit" className={btnPrimary} disabled={busy}>
          <Upload className="size-3.5" /> {busy ? "Đang lưu…" : "Lưu nguồn thủ công"}
        </button>
        <span className="text-[12px] text-ink-mute">Không tự duyệt phiếu, không tự đổi trạng thái hồ sơ.</span>
      </div>
    </form>
  );
}

function ExcerptsEditor({ caseId, excerpts, onChanged }: { caseId: number; excerpts: CopilotExcerpt[]; onChanged: () => void }) {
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
      setOk("Đã thêm và duyệt riêng trích đoạn đã che.");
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
    <section aria-label="Trích đoạn gửi LLM" className="space-y-2 rounded-xl border border-line bg-paper p-3">
      <h4 className="text-[13px] font-bold text-ink">Trích đoạn đã che & duyệt riêng từng phần</h4>
      <p className="text-[12px] text-ink-mute">
        Chỉ trích đoạn đang duyệt và chưa bị thu hồi mới được gửi tới LLM ở các lượt sau.
      </p>
      {excerpts.length === 0 ? (
        <p className="text-[12.5px] text-ink-faint">Chưa có trích đoạn nào được duyệt.</p>
      ) : (
        <ul className="space-y-1.5">
          {excerpts.map((x) => (
            <li key={x.id} className="rounded-lg border border-line bg-surface p-2.5 text-[13px]">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="font-mono text-[12px] text-ink-faint">#{x.id}</span>
                  <Badge dot={x.revoked_at ? "bg-line-2" : "bg-ok"}
                    tone={x.revoked_at ? "bg-surface-2 border border-line text-ink-mute" : "bg-surface-2 border border-line text-ok"}>
                    {x.revoked_at ? "Đã thu hồi" : "Đang duyệt"}
                  </Badge>
                  <span className="text-[12px] text-ink-mute">Trường: {x.source_field || "—"}</span>
                </div>
                {!x.revoked_at && (
                  <button type="button" className={btn} onClick={() => void revoke(x.id)}>Thu hồi</button>
                )}
              </div>
              <p className="mt-1 whitespace-pre-wrap text-ink-body">{x.redacted_text}</p>
              {x.approved_at && <p className="mt-1 text-[11.5px] text-ink-faint">Duyệt lúc {when(x.approved_at)}</p>}
            </li>
          ))}
        </ul>
      )}
      {revokeError && <p role="alert" className="text-[13px] font-semibold text-err">{revokeError}</p>}
      <form onSubmit={submit} className="space-y-2 border-t border-line pt-2">
        <div className="grid gap-2 md:grid-cols-[220px_minmax(0,1fr)]">
          <label className={labelCls}>
            Trường nguồn
            <input className={input} value={sourceField} onChange={(e) => setSourceField(e.target.value)}
              placeholder="note, question…" />
          </label>
          <label className={labelCls}>
            Nội dung đã che thông tin cá nhân
            <textarea className={textarea} rows={2} value={text} onChange={(e) => setText(e.target.value)}
              placeholder="Thay email/SĐT bằng [đã che] trước khi lưu…" />
          </label>
        </div>
        {error && <p role="alert" className="text-[13px] font-semibold text-err">{error}</p>}
        {ok && <p role="status" className="text-[13px] font-semibold text-ok">{ok}</p>}
        <button type="submit" className={btnPrimary} disabled={busy}>
          {busy ? "Đang lưu…" : "Thêm & duyệt trích đoạn"}
        </button>
      </form>
    </section>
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
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-[13px] font-bold text-ink">So sánh bản gốc Agent và bản sửa</h4>
        <span className="text-[12px] text-ink-mute">“−” bản gốc · “+” bản sửa</span>
      </div>
      <pre aria-label="So sánh bản gốc Agent và bản sửa" className="max-h-64 overflow-auto rounded-xl border border-line bg-surface-2 p-2.5 font-mono text-[11.5px] leading-relaxed">
        {lines.map((line, idx) => (
          <div key={idx}
            className={line.sign === "+" ? "bg-[#DCFCE7] text-[#14532D]" : line.sign === "-" ? "bg-[#FEE2E2] text-[#7F1D1D]" : "text-ink-soft"}>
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
    verdict: src.verdict ?? (detail.case.source_kind === "feedback" && detail.case.feedback_kind === "rating" ? "triage_only" : "unverified"),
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
}: {
  detail: CopilotCaseDetail;
  latestRun: CopilotRun | null;
  onChanged: () => void;
}) {
  const caseId = detail.case.id;
  const approvals = useMemo(() => [...detail.approvals].sort((a, b) => b.id - a.id), [detail.approvals]);
  const latestApproval: CopilotApproval | null = approvals[0] ?? null;
  const agentOriginal = useMemo<DraftDecision>(
    () =>
      latestRun?.draft ??
      detail.latest_run?.draft ??
      latestApproval?.decision ??
      defaultDecision(detail, latestRun),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [detail, latestRun],
  );
  const initial = useMemo<DraftDecision>(
    () => latestApproval?.decision ?? latestRun?.draft ?? detail.latest_run?.draft ?? defaultDecision(detail, latestRun),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [detail, latestRun],
  );
  const [verdict, setVerdict] = useState(initial.verdict);
  const [checkDate, setCheckDate] = useState(initial.check_as_of_date || detail.case.check_as_of_date || todayVN());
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
  const [conflicts, setConflicts] = useState<ConflictRow[]>([{ conflictIds: [], resolveIds: [], reason: "" }]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ok, setOk] = useState<string | null>(null);

  const resetKey = `${caseId}:${latestApproval?.id ?? "none"}:${latestRun?.id ?? detail.latest_run?.id ?? "none"}:${latestRun?.status ?? detail.latest_run?.status ?? ""}`;
  useEffect(() => {
    setVerdict(initial.verdict);
    setCheckDate(initial.check_as_of_date || detail.case.check_as_of_date || todayVN());
    setSummary(initial.summary);
    setProposedAction(initial.proposed_action);
    setMissingText(initial.missing_items.join("\n"));
    setClaimsJson(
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
    setConflicts([{ conflictIds: [], resolveIds: [], reason: "" }]);
    setError(null);
    setOk(null);
    // Chỉ nạp lại khi đổi hồ sơ / phiên bản duyệt / run; lỗi 422 không đổi resetKey.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resetKey]);

  const currentDecision: DraftDecision = useMemo(() => {
    let claims: DraftDecision["claims"] = initial.claims;
    try {
      const parsed: unknown = JSON.parse(claimsJson || "[]");
      if (Array.isArray(parsed)) claims = parsed as DraftDecision["claims"];
    } catch {
      claims = [];
    }
    return {
      verdict,
      check_as_of_date: checkDate,
      summary,
      proposed_action: proposedAction,
      claims,
      missing_items: missingText.split("\n").map((s) => s.trim()).filter(Boolean),
      policy_violations: [],
    };
  }, [checkDate, claimsJson, initial.claims, missingText, proposedAction, summary, verdict]);

  const toggleId = (row: number, key: "conflictIds" | "resolveIds", evidenceId: number) => {
    setConflicts((prev) => prev.map((r, i) => {
      if (i !== row) return r;
      const list = r[key];
      return { ...r, [key]: list.includes(evidenceId) ? list.filter((x) => x !== evidenceId) : [...list, evidenceId] };
    }));
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setOk(null);
    let parsedClaims: unknown;
    try {
      parsedClaims = JSON.parse(claimsJson || "[]");
    } catch {
      setError("Nhận định (JSON) không hợp lệ — dữ liệu đang sửa vẫn được giữ nguyên.");
      return;
    }
    if (!Array.isArray(parsedClaims)) {
      setError("Nhận định (JSON) phải là một mảng.");
      return;
    }
    const finalDecision: DraftDecision = {
      verdict,
      check_as_of_date: checkDate,
      summary,
      proposed_action: proposedAction,
      claims: parsedClaims as DraftDecision["claims"],
      missing_items: missingText.split("\n").map((s) => s.trim()).filter(Boolean),
      policy_violations: [],
    };
    const resolutions: ConflictResolution[] = conflicts
      .filter((r) => r.reason.trim() || r.conflictIds.length || r.resolveIds.length)
      .map((r) => ({ conflicting_evidence_ids: r.conflictIds, resolving_evidence_ids: r.resolveIds, reason: r.reason.trim() }));
    const runDraft = latestRun?.draft ?? detail.latest_run?.draft ?? null;
    const runId = runDraft ? (latestRun?.id ?? detail.latest_run?.id ?? null) : null;
    const supersedes = latestApproval?.id;
    setBusy(true);
    try {
      await approveCase(caseId, {
        approval_mode: runId != null ? "ai_assisted" : "manual",
        run_id: runId ?? undefined,
        agent_draft_snapshot: runId != null ? agentOriginal : undefined,
        supersedes_approval_id: supersedes ?? undefined,
        decision: finalDecision,
        conflict_resolutions: resolutions,
      });
      setOk(supersedes ? "Đã tạo đính chính — bản duyệt cũ vẫn được giữ nguyên." : "Đã duyệt phiếu. Feedback và hồ sơ không tự đóng.");
      onChanged();
    } catch (err) {
      // Hiện nguyên văn detail 422 của EvidencePolicy và giữ nguyên mọi ô đang sửa.
      setError(errorText(err, "Không duyệt được phiếu."));
    } finally {
      setBusy(false);
    }
  };

  const originalLabel = latestApproval ? "Bản đã duyệt gần nhất" : "Bản gốc của Agent";

  return (
    <form onSubmit={submit} aria-label="Duyệt hoặc đính chính phiếu" className="space-y-3 rounded-xl border border-line bg-paper p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-[13px] font-bold text-ink">{latestApproval ? "Thêm đính chính (append-only)" : "Duyệt phiếu thủ công"}</h4>
        <span className="text-[12px] text-ink-mute">
          {latestApproval ? `Kế thừa bản duyệt #${latestApproval.id}` : "Không bắt buộc có run AI"}
        </span>
      </div>
      <div className="grid gap-2 md:grid-cols-3">
        <label className={labelCls}>
          Kết luận
          <select className={input} value={verdict} onChange={(e) => setVerdict(e.target.value)}>
            {VERDICTS.map((v) => <option key={v} value={v}>{VERDICT_LABEL[v]}</option>)}
          </select>
        </label>
        <label className={labelCls}>
          Ngày kiểm tra (Asia/Ho_Chi_Minh)
          <input className={input} type="date" value={checkDate} onChange={(e) => setCheckDate(e.target.value)} />
        </label>
        <label className={labelCls}>
          Đề xuất xử lý
          <input className={input} value={proposedAction} onChange={(e) => setProposedAction(e.target.value)}
            placeholder="Giữ chờ, bổ sung nguồn…" />
        </label>
      </div>
      <label className={labelCls}>
        Tóm tắt kết luận
        <textarea className={textarea} rows={3} value={summary} onChange={(e) => setSummary(e.target.value)} />
      </label>
      <div className="grid gap-2 md:grid-cols-2">
        <label className={labelCls}>
          Còn thiếu (mỗi dòng một mục)
          <textarea className={textarea} rows={3} value={missingText} onChange={(e) => setMissingText(e.target.value)} />
        </label>
        <label className={labelCls}>
          Nhận định & liên kết bằng chứng (JSON)
          <textarea className={textarea} rows={3} value={claimsJson} onChange={(e) => setClaimsJson(e.target.value)} />
        </label>
      </div>
      <DiffView original={agentOriginal} edited={currentDecision} />
      <section aria-label="Giải trình xung đột nguồn" className="space-y-2 rounded-xl border border-line-2 bg-surface p-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h4 className="text-[13px] font-bold text-ink">Giải trình nguồn trái chiều (nếu có)</h4>
          <button type="button" className={btn}
            onClick={() => setConflicts((c) => [...c, { conflictIds: [], resolveIds: [], reason: "" }])}>
            <Plus className="size-3.5" /> Thêm giải trình
          </button>
        </div>
        {conflicts.map((row, index) => (
          <fieldset key={index} className="rounded-lg border border-line bg-paper p-2.5">
            <legend className="px-1 text-[12px] font-bold text-ink-mute">Giải trình #{index + 1}</legend>
            {detail.evidences.length === 0 ? (
              <p className="text-[12px] text-ink-faint">Hồ sơ chưa có bằng chứng để chọn.</p>
            ) : (
              <div className="grid gap-2 md:grid-cols-2">
                <fieldset>
                  <legend className="text-[12px] font-semibold text-ink-soft">Nguồn trái chiều</legend>
                  <div className="mt-1 flex flex-col gap-1">
                    {detail.evidences.map((ev) => (
                      <label key={`c-${ev.id}`} className="flex items-start gap-2 text-[12.5px] text-ink-soft">
                        <input type="checkbox"
                          aria-label={`Nguồn trái chiều #${ev.id}`}
                          checked={row.conflictIds.includes(ev.id)}
                          onChange={() => toggleId(index, "conflictIds", ev.id)} />
                        <span>#{ev.id} · {EVIDENCE_KIND_LABEL[ev.evidence_kind] ?? ev.evidence_kind} · {ev.excerpt_text || ev.url || "—"}</span>
                      </label>
                    ))}
                  </div>
                </fieldset>
                <fieldset>
                  <legend className="text-[12px] font-semibold text-ink-soft">Nguồn giải quyết</legend>
                  <div className="mt-1 flex flex-col gap-1">
                    {detail.evidences.map((ev) => (
                      <label key={`r-${ev.id}`} className="flex items-start gap-2 text-[12.5px] text-ink-soft">
                        <input type="checkbox"
                          aria-label={`Nguồn giải quyết #${ev.id}`}
                          checked={row.resolveIds.includes(ev.id)}
                          onChange={() => toggleId(index, "resolveIds", ev.id)} />
                        <span>#{ev.id} · {EVIDENCE_KIND_LABEL[ev.evidence_kind] ?? ev.evidence_kind} · {ev.excerpt_text || ev.url || "—"}</span>
                      </label>
                    ))}
                  </div>
                </fieldset>
              </div>
            )}
            <label className={`${labelCls} mt-2`}>
              Lý do giải trình
              <textarea className={textarea} rows={2} value={row.reason}
                onChange={(e) => setConflicts((prev) => prev.map((r, i) => (i === index ? { ...r, reason: e.target.value } : r)))}
                placeholder="Nêu căn cứ làm rõ đối tượng, phạm vi và ngày áp dụng…" />
            </label>
            {conflicts.length > 1 && (
              <div className="mt-1.5 flex justify-end">
                <button type="button" className={btn} onClick={() => setConflicts((prev) => prev.filter((_, i) => i !== index))}>
                  Bỏ giải trình
                </button>
              </div>
            )}
          </fieldset>
        ))}
      </section>
      {error && <p role="alert" className="text-[13px] font-semibold text-err">{error}</p>}
      {ok && <p role="status" className="text-[13px] font-semibold text-ok">{ok}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <button type="submit" className={btnPrimary} disabled={busy}>
          <Check className="size-3.5" /> {busy ? "Đang lưu…" : latestApproval ? "Tạo đính chính" : "Duyệt phiếu"}
        </button>
        <span className="text-[12px] text-ink-mute">
          {originalLabel}: các trường thay đổi hiện trong diff phía trên.
        </span>
      </div>
    </form>
  );
}

function pickString(data: Record<string, unknown>, keys: string[]): string | null {
  for (const key of keys) {
    const value = data[key];
    if (typeof value === "string" && value.trim()) return value;
    if (typeof value === "number") return String(value);
    if (value && typeof value === "object" && !Array.isArray(value)) {
      const nested = JSON.stringify(value);
      if (nested && nested !== "{}") return nested.length > 240 ? `${nested.slice(0, 237)}…` : nested;
    }
  }
  return null;
}

function RunEventList({ events }: { events: CopilotRunEvent[] }) {
  if (events.length === 0) {
    return <p className="text-[12.5px] text-ink-mute">Đang chờ sự kiện tiến trình…</p>;
  }
  return (
    <ol className="space-y-1.5" aria-label="Tiến trình điều tra">
      {events.map((ev, index) => {
        const tool = pickString(ev.data, ["tool_name"]);
        const node = pickString(ev.data, ["node_name", "node"]);
        const source = pickString(ev.data, ["url", "final_url"]);
        const error = pickString(ev.data, ["reason", "error_type", "error_code", "code", "message"]);
        const result = pickString(ev.data, ["verdict", "summary", "status"]);
        const costRaw = ev.data.cost_usd;
        const cost = typeof costRaw === "number" ? costRaw : null;
        return (
          <li key={`${ev.seq ?? index}-${ev.type}`} className="rounded-lg border border-line bg-surface px-2.5 py-1.5 text-[12.5px]">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold text-ink">{ev.type}</span>
              <span className="flex items-center gap-2 font-mono text-[11px] text-ink-faint">
                {ev.seq != null && <span>seq {ev.seq}</span>}
                {cost != null && <span>{usd(cost)}</span>}
              </span>
            </div>
            <div className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5 text-ink-mute">
              {node && <span>Bước: {node}</span>}
              {tool && <span>Công cụ: <code className="code">{tool}</code></span>}
              {source && <span className="break-all">Nguồn: {source}</span>}
              {result && <span>Kết quả: {result}</span>}
              {error && <span className="font-semibold text-err">Lỗi: {error}</span>}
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
  const engineAllowed = !run.engine_mode || allowedEngines.length === 0 || allowedEngines.includes(run.engine_mode as EngineMode);
  const resumeBlockedReason = paused
    ? gateReason ?? (!engineAllowed ? `Nhánh “${String(run.engine_mode)}” không được phép theo chính sách hiện tại.` : null)
    : null;
  const lastEvent = events.length ? events[events.length - 1] : null;
  const latestValue = (keys: string[]) => {
    for (let i = events.length - 1; i >= 0; i -= 1) {
      const found = pickString(events[i].data, keys);
      if (found) return found;
    }
    return null;
  };
  const currentNode = events.length ? latestValue(["node_name", "node"]) : null;
  const currentTool = events.length ? latestValue(["tool_name"]) : null;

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
    <section aria-label="Tiến trình điều tra" className="space-y-2 rounded-xl border border-brand-200 bg-brand-50 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h4 className="text-[13px] font-bold text-ink">Run #{run.id}</h4>
          <Badge dot={running ? "bg-brand-500 animate-pulse" : paused ? "bg-st-warning" : "bg-line-2"}
            tone="bg-surface border border-line text-ink-soft">
            {RUN_STATUS_LABEL[run.status] ?? run.status}
          </Badge>
          {run.engine_mode && <span className="font-mono text-[11.5px] text-ink-mute">{run.engine_mode}</span>}
        </div>
        <div className="flex items-center gap-2">
          {running && (
            <button type="button" className={btnDanger} disabled={busy} onClick={() => void act(() => onStop(run.id), "Không dừng được run.")}>
              <Square className="size-3.5" /> Dừng
            </button>
          )}
          {paused && (
            <button type="button" className={btnPrimary} disabled={busy || !!resumeBlockedReason}
              onClick={() => void act(() => onResume(run.id), "Không tiếp tục được run.")}>
              <Play className="size-3.5" /> Tiếp tục
            </button>
          )}
        </div>
      </div>
      {paused && (
        <div role="alert" className="flex items-start gap-2 rounded-lg border border-warn-line bg-warn-bg px-3 py-2 text-[12.5px] text-warn-title">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" />
          <div>
            <p className="font-semibold">Backend hoặc PC đã khởi động lại — run đang tạm dừng, không tự gọi lại dịch vụ ngoài.</p>
            {run.last_call_uncertain && (
              <p>Lượt gọi đang dở lúc tắt máy có thể chưa quyết toán; hệ thống đã giữ bảo thủ 100% khoản đặt giữ.</p>
            )}
            {resumeBlockedReason && <p className="font-semibold">{resumeBlockedReason}</p>}
          </div>
        </div>
      )}
      <dl className="grid grid-cols-2 gap-2 text-[12.5px] sm:grid-cols-4">
        <div><dt className="text-ink-mute">Bước hiện tại</dt><dd className="font-semibold text-ink">{currentNode ?? `#${(run.step_count ?? 0) + (running ? 1 : 0)}`}</dd></div>
        <div><dt className="text-ink-mute">Công cụ</dt><dd className="font-semibold text-ink">{currentTool ?? "—"}</dd></div>
        <div><dt className="text-ink-mute">Chi phí</dt><dd className="font-mono font-semibold text-ink">{usd(run.cost_usd)}</dd></div>
        <div><dt className="text-ink-mute">Kết nối</dt><dd className="font-semibold text-ink">{streamState === "closed" ? "Đã đóng" : streamState === "live" ? "Đang nhận" : streamState === "reconnecting" ? "Đang nối lại (Last-Event-ID)" : streamState}</dd></div>
      </dl>
      <RunEventList events={events} />
      {error && <p role="alert" className="text-[13px] font-semibold text-err">{error}</p>}
      {localError && <p role="alert" className="text-[13px] font-semibold text-err">{localError}</p>}
    </section>
  );
}

function CasesList({
  cases,
  selectedId,
  onSelect,
}: {
  cases: CopilotCaseList[];
  selectedId: number | null;
  onSelect: (id: number) => void;
}) {
  return (
    <aside className={`${card} p-2`} aria-label="Danh sách hồ sơ">
      <div className="px-2 py-1.5 text-[12px] font-bold text-ink-mute">Hồ sơ rà soát ({cases.length})</div>
      <div className="max-h-[70vh] space-y-1 overflow-y-auto">
        {cases.map((c) => (
          <button key={c.id} type="button" onClick={() => onSelect(c.id)}
            aria-current={c.id === selectedId ? "true" : undefined}
            className={`block w-full rounded-xl border px-3 py-2.5 text-left transition-colors ${
              c.id === selectedId ? "border-brand-200 bg-brand-50" : "border-transparent hover:bg-surface-2"
            }`}>
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono text-[12px] text-ink-faint">#{c.id}</span>
              <CaseStatusBadge status={c.status} />
            </div>
            <div className="mt-1 text-[13px] font-semibold text-ink">
              {c.target_doc_id ?? `Hồ sơ #${c.id}`}
            </div>
            <div className="mt-0.5 flex flex-wrap items-center gap-x-2 text-[11.5px] text-ink-mute">
              <span>{SOURCE_LABEL[c.source_kind] ?? c.source_kind}</span>
              {c.target_provision_ref && <span>{c.target_provision_ref}</span>}
              {c.feedback_kind && c.feedback_id != null && (
                <span>{c.feedback_kind} #{c.feedback_id}</span>
              )}
            </div>
            {c.due_at && <div className="mt-0.5 text-[11.5px] text-ink-faint">Hạn: {shortDate(c.due_at)}</div>}
          </button>
        ))}
        {cases.length === 0 && <p className="px-3 py-6 text-center text-[13px] text-ink-faint">Chưa có hồ sơ nào.</p>}
      </div>
    </aside>
  );
}

type CopilotCaseList = ReturnType<typeof useCopilot>["cases"][number];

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
    openFromFeedback,
  } = useCopilot();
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
  }, [selectedCaseId]);

  const detail = caseDetail && caseDetail.case.id === selectedCaseId ? caseDetail : null;
  const caseInfo = detail?.case ?? cases.find((c) => c.id === selectedCaseId) ?? null;
  const activeForCase = activeRun && detail && (activeRun.case_id === detail.case.id || activeRun.case_id == null)
    ? activeRun
    : null;
  const displayRun: CopilotRun | null = detail ? activeForCase ?? detail.latest_run : null;
  const otherActiveRun = activeRun && activeRun.status === "running" && activeRun.case_id != null && activeRun.case_id !== selectedCaseId
    ? activeRun
    : null;
  const startBlockedReason = runGate
    ?? (otherActiveRun ? `Hồ sơ #${otherActiveRun.case_id} đang chạy — hãy dừng hoặc chờ hoàn tất.` : null)
    ?? (displayRun && (displayRun.status === "running" || displayRun.status === "paused_restart")
      ? `Run #${displayRun.id} đang ${displayRun.status === "running" ? "chạy" : "tạm dừng"} — hãy dừng hoặc tiếp tục thay vì tạo run mới.`
      : null)
    ?? (policy?.status !== "accepted" ? "Chính sách chạy điều tra chưa ở trạng thái accepted." : null)
    ?? (allowedEngines.length === 0 ? "Không có nhánh điều tra được phép." : null);
  const engineToRun = engineChoice && allowedEngines.includes(engineChoice) ? engineChoice : defaultEngine;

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
      setActionOk(`Đã khởi chạy điều tra bằng nhánh ${String(run.engine_mode ?? engineToRun)}.`);
    } catch (err) {
      // 403/409/402 từ backend: hiện nguyên văn detail cạnh thao tác.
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
  const detailSubtitle = detail?.feedback?.address || detail?.feedback?.reason || "Chưa có mô tả câu hỏi cần kiểm tra.";
  const missingItems = finalDecision?.missing_items ?? [];
  const policyBlockedMessage = policy?.status === "pending"
    ? "Chính sách quyền chạy: chưa có báo cáo nghiệm thu hợp lệ (pending) — khóa điều tra, vẫn thao tác thủ công."
    : policy?.status === "manual_only"
      ? "Chính sách quyền chạy: cả hai nhánh trượt nghiệm thu (manual_only) — chỉ xử lý thủ công."
      : null;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <FolderKanban className="size-4 text-brand-600" />
          <h1 className="text-[16px] font-bold text-ink">Hồ sơ rà soát</h1>
          {budget && (
            <span className={`font-mono text-[12px] ${runGate ? "font-semibold text-warn-title" : "text-ink-mute"}`}>
              Ngân sách Copilot {usd(budget.spent)} / ${budget.limit.toFixed(2)}
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className={btn} onClick={() => refreshCases()}>
            <RefreshCw className="size-3.5" /> Tải lại
          </button>
          <button type="button" className={btn} disabled={syncBusy} onClick={() => void onSync()}>
            <History className="size-3.5" /> {syncBusy ? "Đang đồng bộ…" : "Đồng bộ lịch"}
          </button>
          <button type="button" className={btn} onClick={() => void onExport()}>
            <Download className="size-3.5" /> Xuất CSV
          </button>
        </div>
      </div>
      {syncError && <p role="alert" className="text-[13px] font-semibold text-err">{syncError}</p>}
      {exportError && <p role="alert" className="text-[13px] font-semibold text-err">{exportError}</p>}
      {casesError && <p role="alert" className="text-[13px] font-semibold text-err">{casesError}</p>}
      {policyBlockedMessage && (
        <p role="status" className="rounded-xl border border-warn-line bg-warn-bg px-3 py-2 text-[13px] text-warn-title">
          {policyBlockedMessage}
        </p>
      )}
      {budget && runGate && policy?.status === "accepted" && (
        <p role="status" className="rounded-xl border border-warn-line bg-warn-bg px-3 py-2 text-[13px] text-warn-title">
          {runGate}
        </p>
      )}
      {budgetError && (
        <p role="status" className="text-[12.5px] text-warn-title">{budgetError}</p>
      )}

      <div className="grid items-start gap-4 xl:grid-cols-[290px_minmax(0,1fr)]">
        <CasesList cases={cases} selectedId={selectedCaseId} onSelect={selectCase} />
        <div className="min-w-0 space-y-4">
          {!selectedCaseId && !detailLoading && <p className="text-[13px] text-ink-mute">Chọn một hồ sơ ở danh sách bên trái.</p>}
          {detailLoading && !detail && <p className="text-[13px] text-ink-mute">Đang tải chi tiết hồ sơ…</p>}
          {detailError && <p role="alert" className="text-[13px] font-semibold text-err">{detailError}</p>}
          {detail && caseInfo && (
            <article className={`${card} space-y-5 p-4 sm:p-5`}>
              <header className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-4">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-[12px] font-semibold text-brand-600">Hồ sơ #{detail.case.id}</span>
                    <CaseStatusBadge status={detail.case.status} />
                    <Badge dot="bg-line-2" tone="bg-surface-2 border border-line text-ink-mute">
                      {SOURCE_LABEL[detail.case.source_kind] ?? detail.case.source_kind}
                    </Badge>
                  </div>
                  <h2 className="mt-1 text-[18px] font-bold text-ink">
                    {detailTitle}
                  </h2>
                  <p className="mt-1 text-[13.5px] text-ink-mute">
                    {detailSubtitle}
                  </p>
                  {detail.case.target_doc_id && (
                    <span className="cite mt-2">
                      <FileText className="size-3.5" />
                      {detail.case.target_doc_id}
                      {detail.case.target_provision_ref ? ` · ${detail.case.target_provision_ref}` : ""}
                    </span>
                  )}
                </div>
              </header>

              {/* 1. Cần kiểm tra gì */}
              <section aria-labelledby="case-check-title" className="space-y-2.5">
                <h3 id="case-check-title" className="text-[14px] font-bold text-ink">Cần kiểm tra</h3>
                <dl className="grid gap-x-4 gap-y-1.5 text-[13px] md:grid-cols-2">
                  <div><dt className="inline text-ink-mute">Văn bản / đối tượng: </dt><dd className="inline font-mono text-ink">{detail.case.target_doc_id ?? "—"}</dd></div>
                  <div><dt className="inline text-ink-mute">Cấp phạm vi: </dt><dd className="inline text-ink">{detail.case.target_scope_level ? SCOPE_LABEL[detail.case.target_scope_level] ?? detail.case.target_scope_level : "—"}{detail.case.target_provision_ref ? ` · ${detail.case.target_provision_ref}` : ""}</dd></div>
                  <div><dt className="inline text-ink-mute">Ngày kiểm tra: </dt><dd className="inline text-ink">{shortDate(detail.case.check_as_of_date)}</dd></div>
                  <div><dt className="inline text-ink-mute">Hạn xử lý: </dt><dd className="inline text-ink">{when(detail.case.due_at)}</dd></div>
                  {detail.case.source_kind === "feedback" && (
                    <div><dt className="inline text-ink-mute">Phản hồi: </dt><dd className="inline text-ink">{detail.case.feedback_kind ?? "?"} #{detail.case.feedback_id ?? "?"} {feedbackClosed ? "· đã đóng" : "· đang mở"}</dd></div>
                  )}
                  {detail.case.closed_at && (
                    <div><dt className="inline text-ink-mute">Đóng hồ sơ lúc: </dt><dd className="inline text-ink">{when(detail.case.closed_at)}</dd></div>
                  )}
                </dl>
                {displayRun && (
                  <RunPanel
                    run={displayRun}
                    events={activeRun?.id === displayRun.id ? runEvents : []}
                    streamState={activeRun?.id === displayRun.id ? streamState : "idle"}
                    error={activeRun?.id === displayRun.id ? runError : null}
                    gateReason={runGate}
                    allowedEngines={allowedEngines}
                    onStop={stopInvestigation}
                    onResume={resumeInvestigation}
                  />
                )}
              </section>

              {/* 2. Bằng chứng */}
              <section aria-labelledby="case-evidence-title" className="space-y-3 border-t border-line pt-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 id="case-evidence-title" className="text-[14px] font-bold text-ink">Bằng chứng ({detail.evidences.length})</h3>
                </div>
                {detail.evidences.length === 0 ? (
                  <p className="text-[13px] text-ink-faint">Chưa có bằng chứng trong hồ sơ.</p>
                ) : (
                  <div className="space-y-2">
                    {detail.evidences.map((ev) => <EvidenceCard key={ev.id} ev={ev} />)}
                  </div>
                )}
                <EvidenceForm
                  caseId={detail.case.id}
                  defaultTargetDoc={detail.case.target_doc_id ?? ""}
                  onAdded={() => { refreshCase(); refreshCases(); }}
                />
                <ExcerptsEditor caseId={detail.case.id} excerpts={detail.excerpts} onChanged={refreshCase} />
              </section>

              {/* 3. Còn thiếu */}
              <section aria-labelledby="case-missing-title" className="space-y-2 border-t border-line pt-4">
                <h3 id="case-missing-title" className="flex items-center gap-1.5 text-[14px] font-bold text-ink">
                  <ShieldAlert className="size-4 text-warn-title" /> Còn thiếu
                </h3>
                {missingItems.length === 0 ? (
                  <p className="text-[13px] text-ink-faint">Không có mục thiếu được ghi nhận.</p>
                ) : (
                  <div className="rounded-xl border border-warn-line bg-warn-bg px-3 py-2.5 text-[13px] text-warn-title">
                    <ul className="list-disc space-y-1 pl-5">
                      {missingItems.map((item) => <li key={item}>{item}</li>)}
                    </ul>
                  </div>
                )}
              </section>

              {/* 4. Đề xuất */}
              <section aria-labelledby="case-proposal-title" className="space-y-2 border-t border-line pt-4">
                <h3 id="case-proposal-title" className="text-[14px] font-bold text-ink">
                  {detail.approvals.length > 0 ? "Kết luận đã duyệt" : "Đề xuất"}
                </h3>
                {finalDecision ? (
                  <div className="space-y-2 text-[13.5px]">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge dot="bg-brand-500" tone="bg-brand-50 border border-brand-200 text-brand-600">
                        {VERDICT_LABEL[finalDecision.verdict] ?? finalDecision.verdict}
                      </Badge>
                      <span className="text-[12px] text-ink-mute">Ngày kiểm tra {shortDate(finalDecision.check_as_of_date)}</span>
                    </div>
                    <p className="whitespace-pre-wrap leading-relaxed text-ink-body">{finalDecision.summary || "Chưa có tóm tắt."}</p>
                    {finalDecision.proposed_action && (
                      <p className="text-ink-soft"><span className="font-semibold text-ink">Đề xuất xử lý: </span>{finalDecision.proposed_action}</p>
                    )}
                    {finalDecision.claims.length > 0 && (
                      <ul className="list-disc space-y-1 pl-5 text-[13px] text-ink-soft">
                        {finalDecision.claims.map((c, i) => (
                          <li key={i}>
                            {c.statement || "Nhận định"} — bằng chứng: {c.evidence_ids.length ? c.evidence_ids.map((id) => `#${id}`).join(", ") : "chưa gắn"}
                            {c.locator ? ` · ${c.locator}` : ""}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                ) : (
                  <p className="text-[13px] text-ink-faint">
                    Chưa có bản nháp hay phiếu được duyệt. Có thể bổ sung bằng chứng thủ công và duyệt phiếu ngay bên dưới.
                  </p>
                )}
              </section>

              {/* 5. Thao tác Admin */}
              <section aria-labelledby="case-actions-title" className="space-y-4 border-t border-line pt-4">
                <h3 id="case-actions-title" className="text-[14px] font-bold text-ink">Thao tác Admin</h3>
                <div className="space-y-2 rounded-xl border border-line bg-paper p-3">
                  <div className="flex flex-wrap items-end gap-2">
                    {allowedEngines.length > 1 ? (
                      <label className={labelCls}>
                        Nhánh điều tra (chỉ nhánh đạt)
                        <select aria-label="Nhánh điều tra" className={input} value={engineChoice ?? ""}
                          disabled={!!startBlockedReason}
                          onChange={(e) => setEngineChoice(e.target.value as EngineMode)}>
                          {allowedEngines.map((m) => <option key={m} value={m}>{m}</option>)}
                        </select>
                      </label>
                    ) : (
                      <p className="text-[12.5px] text-ink-soft">
                        Nhánh được phép: <span className="font-mono font-semibold text-ink">{allowedEngines.join(", ") || "—"}</span>
                        {defaultEngine && <span className="text-ink-mute"> · mặc định {defaultEngine}</span>}
                      </p>
                    )}
                    <button type="button" className={btnPrimary} disabled={starting || !!startBlockedReason}
                      aria-disabled={!!startBlockedReason}
                      onClick={() => void onStart()}>
                      <Play className="size-3.5" /> {starting ? "Đang khởi chạy…" : detail.latest_run ? "Điều tra lại" : "Điều tra"}
                    </button>
                  </div>
                  {startBlockedReason && (
                    <p role="status" className="text-[12.5px] font-semibold text-warn-title">
                      {startBlockedReason}
                    </p>
                  )}
                  {actionError && <p role="alert" className="text-[13px] font-semibold text-err">{actionError}</p>}
                  {actionOk && <p role="status" className="text-[13px] font-semibold text-ok">{actionOk}</p>}
                </div>

                <ApprovalForm
                  detail={detail}
                  latestRun={displayRun}
                  onChanged={() => { refreshCase(); refreshCases(); }}
                />

                <div className="flex flex-wrap items-start gap-3 rounded-xl border border-line bg-paper p-3">
                  {detail.case.source_kind === "feedback" && detail.case.feedback_kind && detail.case.feedback_id != null && (
                    <div className="space-y-1">
                      <button type="button" className={btn} disabled={actionBusy || feedbackClosed}
                        onClick={() => void onCloseFeedback()}>
                        <CheckCircle2 className="size-3.5" /> {feedbackClosed ? "Phản hồi đã đóng" : "Đóng phản hồi"}
                      </button>
                      {closeFeedbackError && <p role="alert" className="text-[13px] font-semibold text-err">{closeFeedbackError}</p>}
                    </div>
                  )}
                  <div className="space-y-1">
                    <button type="button" className={btn} disabled={actionBusy || !!detail.case.closed_at}
                      onClick={() => void onCloseCase()}>
                      {detail.case.closed_at ? "Hồ sơ đã đóng" : "Đóng hồ sơ"}
                    </button>
                    {closeCaseError && <p role="alert" className="text-[13px] font-semibold text-err">{closeCaseError}</p>}
                  </div>
                  <p className="max-w-md text-[12px] text-ink-mute">
                    Đóng phản hồi và đóng hồ sơ là hai thao tác tách biệt: không tự đổi hiệu lực corpus, không xoá bản duyệt.
                  </p>
                </div>
              </section>
            </article>
          )}
        </div>
      </div>
    </div>
  );
}
