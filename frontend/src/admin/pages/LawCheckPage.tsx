import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CalendarClock,
  CheckCircle2,
  ExternalLink,
  HelpCircle,
  Play,
  RefreshCw,
  Scale,
  Search,
  Square,
  XCircle,
} from "lucide-react";
import {
  acknowledgeLawCheckResult,
  getDocumentProvisions,
  getLawCheckOverview,
  getLawCheckResults,
  runLawCheck,
  stopLawCheck,
  updateLawCheckSchedule,
  type LawCheckDocument,
  type LawCheckJob,
  type LawCheckResult,
  type LawCheckSchedule,
  type LawCheckStatus,
  type LawProvisionItem,
} from "../api/law-check";
import { ApiError } from "../lib/api";
import { usd } from "../lib/format";

type FilterKey = "all" | "attention" | "up_to_date" | "unchecked";

const STATUS_META: Record<LawCheckStatus, { label: string; tone: string }> = {
  running: { label: "Đang kiểm tra", tone: "bg-brand-50 text-brand-700 border-brand-200" },
  up_to_date: { label: "Còn hiệu lực", tone: "bg-ok-bg text-ok border-ok/30" },
  outdated: { label: "Có sửa đổi", tone: "bg-warn-bg text-warn-title border-warn-line" },
  repealed: { label: "Hết hiệu lực", tone: "bg-err-bg text-err border-err/30" },
  unverified: { label: "Chưa xác minh", tone: "bg-surface-2 text-ink-soft border-line" },
  error: { label: "Lỗi", tone: "bg-err-bg text-err border-err/30" },
};

const CORPUS_STATUS_LABEL: Record<string, string> = {
  "in-force": "Đang hiệu lực",
  "in-force-amended": "Hiệu lực (đã sửa đổi)",
  repealed: "Hết hiệu lực",
  superseded: "Đã thay thế",
};

const fmtDate = (iso: string | null | undefined) => {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString("vi-VN");
};

const fmtDateTime = (iso: string | null | undefined) => {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("vi-VN", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" });
};

const errMsg = (e: unknown, fallback: string) => {
  if (e instanceof ApiError) return e.message || fallback;
  if (e instanceof Error && e.message) return e.message;
  return fallback;
};

function StatusBadge({ status }: { status: LawCheckStatus | null }) {
  if (!status) {
    return (
      <span className="inline-flex items-center rounded-full border border-line bg-surface-2 px-2 py-0.5 text-[11px] font-medium text-ink-faint">
        Chưa kiểm tra
      </span>
    );
  }
  const meta = STATUS_META[status] ?? STATUS_META.unverified;
  return (
    <span className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium ${meta.tone}`}>
      {meta.label}
    </span>
  );
}

export function LawCheckPage({ onRefreshBudget }: { onRefreshBudget?: () => void }) {
  const [docs, setDocs] = useState<LawCheckDocument[]>([]);
  const [schedule, setSchedule] = useState<LawCheckSchedule | null>(null);
  const [activeJob, setActiveJob] = useState<LawCheckJob | null>(null);
  const [selectedDocId, setSelectedDocId] = useState<string | null>(null);
  const [provisions, setProvisions] = useState<LawProvisionItem[]>([]);
  const [history, setHistory] = useState<LawCheckResult[]>([]);
  const [provisionRef, setProvisionRef] = useState("");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<FilterKey>("all");
  const [loading, setLoading] = useState(true);
  const [checkingDoc, setCheckingDoc] = useState(false);
  const [busySchedule, setBusySchedule] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadOverview = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const data = await getLawCheckOverview();
      setDocs(data.documents);
      setSchedule(data.schedule);
      setActiveJob(data.active_job);
      setSelectedDocId((prev) => {
        if (prev && data.documents.some((d) => d.doc_id === prev)) return prev;
        return data.documents[0]?.doc_id ?? null;
      });
    } catch (e) {
      setError(errMsg(e, "Không tải được danh sách văn bản."));
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadOverview();
  }, [loadOverview]);

  // Khi đang chạy batch toàn bộ, tự cập nhật tiến trình mỗi 3 giây.
  useEffect(() => {
    if (!activeJob) return;
    const timer = window.setInterval(() => {
      void loadOverview(true);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [activeJob, loadOverview]);

  useEffect(() => {
    if (!selectedDocId) {
      setProvisions([]);
      setHistory([]);
      return;
    }
    setProvisionRef("");
    let cancelled = false;
    Promise.all([
      getDocumentProvisions(selectedDocId).catch(() => []),
      getLawCheckResults(selectedDocId, 15).catch(() => []),
    ]).then(([provs, hist]) => {
      if (cancelled) return;
      setProvisions(provs);
      setHistory(hist);
    });
    return () => {
      cancelled = true;
    };
  }, [selectedDocId]);

  const counts = useMemo(() => {
    let attention = 0;
    let upToDate = 0;
    let unchecked = 0;
    for (const d of docs) {
      const st = d.latest_check?.status;
      if (!st) unchecked += 1;
      else if (st === "outdated" || st === "repealed") attention += 1;
      else if (st === "up_to_date") upToDate += 1;
    }
    return { total: docs.length, attention, upToDate, unchecked };
  }, [docs]);

  const filteredDocs = useMemo(() => {
    const q = query.trim().toLowerCase();
    return docs.filter((d) => {
      const st = d.latest_check?.status;
      if (filter === "attention" && st !== "outdated" && st !== "repealed") return false;
      if (filter === "up_to_date" && st !== "up_to_date") return false;
      if (filter === "unchecked" && st) return false;
      if (!q) return true;
      return (
        d.doc_id.toLowerCase().includes(q) ||
        d.number.toLowerCase().includes(q) ||
        d.title.toLowerCase().includes(q)
      );
    });
  }, [docs, filter, query]);

  const selectedDoc = useMemo(
    () => docs.find((d) => d.doc_id === selectedDocId) ?? null,
    [docs, selectedDocId],
  );

  const handleCheckSingle = async (customProvision?: string) => {
    if (!selectedDoc || checkingDoc) return;
    setCheckingDoc(true);
    setError(null);
    setNotice(null);
    try {
      const res = await runLawCheck({
        mode: "single",
        doc_id: selectedDoc.doc_id,
        provision_ref: customProvision?.trim() || null,
      });
      await loadOverview(true);
      const hist = await getLawCheckResults(selectedDoc.doc_id, 15);
      setHistory(hist);
      onRefreshBudget?.();
      if (res.result) {
        const meta = STATUS_META[res.result.status];
        setNotice(`Đã kiểm tra ${selectedDoc.number}${customProvision ? ` · ${customProvision}` : ""}: ${meta.label}.`);
      }
    } catch (e) {
      setError(errMsg(e, "Không thể kiểm tra văn bản lúc này."));
    } finally {
      setCheckingDoc(false);
    }
  };

  const handleCheckAll = async () => {
    setError(null);
    setNotice(null);
    try {
      const res = await runLawCheck({ mode: "all" });
      setActiveJob(res.active_job);
      setNotice("Đã bắt đầu kiểm tra toàn bộ văn bản đang hiệu lực.");
    } catch (e) {
      setError(errMsg(e, "Không thể khởi chạy kiểm tra toàn bộ."));
    }
  };

  const handleStopBatch = async () => {
    setError(null);
    try {
      const res = await stopLawCheck();
      setActiveJob(res.active_job);
      setNotice("Đã gửi yêu cầu dừng sau văn bản hiện tại.");
    } catch (e) {
      setError(errMsg(e, "Không thể dừng lượt kiểm tra."));
    }
  };

  const handleToggleSchedule = async () => {
    if (!schedule || busySchedule) return;
    setBusySchedule(true);
    setError(null);
    try {
      const updated = await updateLawCheckSchedule({ enabled: !schedule.enabled });
      setSchedule(updated);
      setNotice(updated.enabled ? `Đã bật tự động kiểm tra mỗi ${updated.interval_days} ngày.` : "Đã tắt lịch kiểm tra tự động.");
    } catch (e) {
      setError(errMsg(e, "Không thể cập nhật lịch tự động."));
    } finally {
      setBusySchedule(false);
    }
  };

  const handleAck = async (resultId: number) => {
    setError(null);
    try {
      await acknowledgeLawCheckResult(resultId);
      await loadOverview(true);
      if (selectedDocId) {
        setHistory(await getLawCheckResults(selectedDocId, 15));
      }
    } catch (e) {
      setError(errMsg(e, "Không thể đánh dấu đã xem."));
    }
  };

  const latest = selectedDoc?.latest_check ?? null;

  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      {/* Thanh trên: tóm tắt + lịch tự động 30 ngày + nút chạy toàn bộ */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-line pb-3">
        <div className="flex items-center gap-2.5">
          <Scale className="size-5 text-brand-600" />
          <div>
            <h1 className="text-[16px] font-bold text-ink">Kiểm tra văn bản luật</h1>
            <p className="text-[12px] text-ink-mute">
              {counts.total} văn bản · {counts.attention} cần cập nhật · {counts.upToDate} còn hiệu lực
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {schedule && (
            <button
              type="button"
              disabled={busySchedule}
              onClick={handleToggleSchedule}
              title={`Lần gần nhất: ${fmtDateTime(schedule.last_run_at)} · Kế tiếp: ${fmtDateTime(schedule.next_run_at)}`}
              className={`inline-flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-[12px] font-medium transition-colors ${
                schedule.enabled
                  ? "border-brand-200 bg-brand-50 text-brand-700 hover:bg-brand-100"
                  : "border-line bg-surface-2 text-ink-mute hover:text-ink"
              }`}
            >
              <CalendarClock className="size-3.5" />
              <span>
                Định kỳ {schedule.interval_days} ngày: {schedule.enabled ? "Bật" : "Tắt"}
              </span>
              {schedule.enabled && schedule.next_run_at && (
                <span className="hidden text-ink-mute sm:inline">· Kế tiếp {fmtDate(schedule.next_run_at)}</span>
              )}
            </button>
          )}

          {activeJob ? (
            <button
              type="button"
              onClick={handleStopBatch}
              className="inline-flex items-center gap-1.5 rounded-xl border border-err bg-err-bg px-3 py-1.5 text-[12px] font-semibold text-err hover:opacity-90"
            >
              <Square className="size-3.5" />
              <span>
                Dừng ({activeJob.completed}/{activeJob.total})
              </span>
            </button>
          ) : (
            <button
              type="button"
              onClick={handleCheckAll}
              className="inline-flex items-center gap-1.5 rounded-xl bg-brand-600 px-3 py-1.5 text-[12px] font-semibold text-white hover:bg-brand-700"
            >
              <Play className="size-3.5" />
              <span>Kiểm tra toàn bộ</span>
            </button>
          )}

          <button
            type="button"
            onClick={() => void loadOverview()}
            aria-label="Tải lại"
            className="inline-flex items-center gap-1 rounded-xl border border-line bg-surface px-2.5 py-1.5 text-[12px] font-medium text-ink-soft hover:bg-surface-2"
          >
            <RefreshCw className={`size-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>
        </div>
      </div>

      {activeJob && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-brand-200 bg-brand-50/60 px-3 py-2 text-[12px] text-ink">
          <span>
            Đang quét {activeJob.completed}/{activeJob.total} văn bản
            {activeJob.current_doc_id ? ` · Hiện tại: ${activeJob.current_doc_id}` : ""}
          </span>
          <span className="font-mono text-ink-mute">
            Sửa đổi: {activeJob.outdated_count + activeJob.repealed_count} · OK: {activeJob.up_to_date_count} · {usd(activeJob.cost_usd)}
          </span>
        </div>
      )}

      {error && (
        <div role="alert" className="rounded-xl border border-err/40 bg-err-bg px-3 py-2 text-[12px] text-err">
          {error}
        </div>
      )}
      {notice && !error && (
        <div role="status" className="rounded-xl border border-brand-200 bg-brand-50 px-3 py-2 text-[12px] text-brand-700">
          {notice}
        </div>
      )}

      {/* Bố cục 2 cột phẳng */}
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 lg:grid-cols-[340px_minmax(0,1fr)]">
        {/* Cột trái: danh sách văn bản */}
        <section className="flex min-h-0 flex-col gap-2.5 border-r-0 lg:border-r lg:border-line lg:pr-4">
          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-ink-faint" />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Tìm số hiệu hoặc tên văn bản..."
              className="h-9 w-full rounded-xl border border-line bg-surface pl-8 pr-3 text-[13px] text-ink placeholder:text-ink-faint focus:border-brand-500 focus:outline-none"
            />
          </div>

          <div className="flex flex-wrap gap-1.5">
            {(
              [
                ["all", `Tất cả (${counts.total})`],
                ["attention", `Cần cập nhật (${counts.attention})`],
                ["up_to_date", `Còn hiệu lực (${counts.upToDate})`],
                ["unchecked", `Chưa kiểm (${counts.unchecked})`],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setFilter(key)}
                className={`rounded-lg px-2 py-1 text-[11px] font-medium transition-colors ${
                  filter === key
                    ? "bg-brand-600 text-white"
                    : "bg-surface-2 text-ink-soft hover:text-ink"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="min-h-0 flex-1 space-y-1 overflow-y-auto pr-1">
            {loading && docs.length === 0 ? (
              <p className="py-6 text-center text-[13px] text-ink-faint">Đang tải danh sách văn bản…</p>
            ) : filteredDocs.length === 0 ? (
              <p className="py-6 text-center text-[13px] text-ink-faint">Không có văn bản phù hợp.</p>
            ) : (
              filteredDocs.map((doc) => {
                const selected = doc.doc_id === selectedDocId;
                return (
                  <button
                    key={doc.doc_id}
                    type="button"
                    onClick={() => setSelectedDocId(doc.doc_id)}
                    className={`w-full rounded-xl border px-3 py-2 text-left transition-colors ${
                      selected
                        ? "border-brand-300 bg-brand-50/70"
                        : "border-transparent hover:bg-surface-2"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-[13px] font-semibold text-ink">{doc.number}</span>
                      <StatusBadge status={doc.latest_check?.status ?? null} />
                    </div>
                    <p className="mt-0.5 line-clamp-1 text-[12px] text-ink-mute">{doc.title}</p>
                    <div className="mt-1 flex items-center justify-between text-[11px] text-ink-faint">
                      <span>{CORPUS_STATUS_LABEL[doc.corpus_status] ?? doc.corpus_status}</span>
                      <span>{doc.latest_check ? fmtDate(doc.latest_check.checked_at) : "Chưa kiểm"}</span>
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </section>

        {/* Cột phải: chi tiết & thao tác kiểm tra */}
        <section className="min-h-0 overflow-y-auto pr-1">
          {!selectedDoc ? (
            <p className="py-12 text-center text-[13px] text-ink-faint">Chọn một văn bản để xem hoặc kiểm tra.</p>
          ) : (
            <div className="space-y-5">
              {/* Header văn bản */}
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-4">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-[17px] font-bold text-ink">{selectedDoc.number}</h2>
                    <StatusBadge status={latest?.status ?? null} />
                  </div>
                  <p className="mt-1 text-[13px] text-ink-soft">{selectedDoc.title}</p>
                  <p className="mt-1 text-[12px] text-ink-faint">
                    Trạng thái corpus: {CORPUS_STATUS_LABEL[selectedDoc.corpus_status] ?? selectedDoc.corpus_status}
                    {selectedDoc.effective ? ` · Hiệu lực từ ${selectedDoc.effective}` : ""}
                  </p>
                </div>

                <button
                  type="button"
                  disabled={checkingDoc}
                  onClick={() => void handleCheckSingle()}
                  className="inline-flex shrink-0 items-center gap-1.5 rounded-xl bg-brand-600 px-3.5 py-2 text-[13px] font-semibold text-white hover:bg-brand-700 disabled:opacity-50"
                >
                  <Play className="size-3.5" />
                  <span>{checkingDoc ? "Đang kiểm tra…" : "Kiểm tra văn bản"}</span>
                </button>
              </div>

              {/* Kiểm tra sâu theo Điều / Khoản / Điểm */}
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (provisionRef.trim()) void handleCheckSingle(provisionRef);
                }}
                className="flex flex-wrap items-center gap-2"
              >
                <input
                  list="law-provisions-list"
                  value={provisionRef}
                  onChange={(e) => setProvisionRef(e.target.value)}
                  placeholder="Kiểm tra riêng Điều / Khoản / Điểm (vd: Điều 7 Khoản 2)..."
                  className="h-9 min-w-[240px] flex-1 rounded-xl border border-line bg-surface px-3 text-[13px] text-ink placeholder:text-ink-faint focus:border-brand-500 focus:outline-none"
                />
                <datalist id="law-provisions-list">
                  {provisions.map((p, idx) =>
                    p.address ? <option key={`${p.id ?? idx}`} value={p.address} /> : null,
                  )}
                </datalist>
                <button
                  type="submit"
                  disabled={checkingDoc || !provisionRef.trim()}
                  className="h-9 rounded-xl border border-line bg-surface px-3 text-[12px] font-semibold text-ink hover:bg-surface-2 disabled:opacity-50"
                >
                  Kiểm tra điều khoản
                </button>
              </form>

              {/* Kết quả kiểm tra mới nhất */}
              {latest ? (
                <div className="space-y-3 border-t border-line pt-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      {latest.status === "up_to_date" && <CheckCircle2 className="size-4 text-ok" />}
                      {latest.status === "outdated" && <AlertTriangle className="size-4 text-warn-title" />}
                      {(latest.status === "repealed" || latest.status === "error") && <XCircle className="size-4 text-err" />}
                      {latest.status === "unverified" && <HelpCircle className="size-4 text-ink-mute" />}
                      <span className="text-[13px] font-semibold text-ink">
                        Kết quả gần nhất
                        {latest.provision_ref ? ` · ${latest.provision_ref}` : " · Toàn văn bản"}
                      </span>
                    </div>
                    <div className="flex items-center gap-2 text-[11px] text-ink-faint">
                      <span>{latest.trigger_kind === "scheduled" ? "Định kỳ 30 ngày" : "Thủ công"}</span>
                      <span>·</span>
                      <span>{fmtDateTime(latest.checked_at)}</span>
                      <span>·</span>
                      <span className="font-mono">{usd(latest.cost_usd)}</span>
                      {(latest.status === "outdated" || latest.status === "repealed") && !latest.acknowledged_at && (
                        <button
                          type="button"
                          onClick={() => void handleAck(latest.id)}
                          className="ml-1 rounded-lg border border-line bg-surface px-2 py-0.5 text-[11px] font-medium text-ink hover:bg-surface-2"
                        >
                          Đánh dấu đã xem
                        </button>
                      )}
                      {latest.acknowledged_at && (
                        <span className="rounded-lg bg-surface-2 px-2 py-0.5 text-[11px] text-ink-mute">
                          Đã xem {fmtDate(latest.acknowledged_at)}
                        </span>
                      )}
                    </div>
                  </div>

                  <p className="text-[13px] leading-relaxed text-ink">{latest.summary}</p>

                  {latest.amending_docs.length > 0 && (
                    <div className="space-y-1.5">
                      <h3 className="text-[12px] font-semibold text-ink-soft">Văn bản sửa đổi / bổ sung phát hiện</h3>
                      <ul className="space-y-1.5">
                        {latest.amending_docs.map((item, i) => (
                          <li key={i} className="rounded-xl border border-warn-line/60 bg-warn-bg/40 px-3 py-2 text-[12px]">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <span className="font-semibold text-ink">
                                {item.doc_number}
                                {item.title ? ` — ${item.title}` : ""}
                              </span>
                              {item.effective_on && (
                                <span className="text-[11px] text-ink-mute">Hiệu lực: {item.effective_on}</span>
                              )}
                            </div>
                            {item.note && <p className="mt-0.5 text-ink-soft">{item.note}</p>}
                            {item.url && (
                              <a
                                href={item.url}
                                target="_blank"
                                rel="noreferrer"
                                className="mt-1 inline-flex items-center gap-1 text-[11px] font-medium text-brand-600 hover:underline"
                              >
                                <span>Xem nguồn chính thức</span>
                                <ExternalLink className="size-3" />
                              </a>
                            )}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {latest.sources.length > 0 && (
                    <div className="space-y-1">
                      <h3 className="text-[12px] font-semibold text-ink-soft">Nguồn đã đối chiếu ({latest.sources.length})</h3>
                      <ul className="space-y-1">
                        {latest.sources.slice(0, 5).map((src, i) => (
                          <li key={i} className="truncate text-[12px]">
                            <a
                              href={src.url}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex items-center gap-1 text-brand-600 hover:underline"
                            >
                              <ExternalLink className="size-3 shrink-0" />
                              <span className="truncate">{src.title || src.url}</span>
                            </a>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              ) : (
                <p className="border-t border-line pt-4 text-[13px] text-ink-faint">
                  Văn bản này chưa được kiểm tra lần nào. Bấm <strong>Kiểm tra văn bản</strong> để đối chiếu nguồn chính thức.
                </p>
              )}

              {/* Lịch sử kiểm tra gần đây */}
              {history.length > 1 && (
                <div className="space-y-2 border-t border-line pt-4">
                  <h3 className="text-[12px] font-semibold text-ink-soft">Lịch sử kiểm tra ({history.length})</h3>
                  <div className="divide-y divide-line">
                    {history.map((item) => (
                      <div key={item.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-[12px]">
                        <div className="flex min-w-0 items-center gap-2">
                          <StatusBadge status={item.status} />
                          <span className="truncate text-ink">
                            {item.provision_ref || "Toàn văn bản"}
                          </span>
                        </div>
                        <div className="flex items-center gap-2 text-[11px] text-ink-faint">
                          <span>{item.trigger_kind === "scheduled" ? "Định kỳ" : "Thủ công"}</span>
                          <span>·</span>
                          <span>{fmtDateTime(item.checked_at)}</span>
                          <span>·</span>
                          <span className="font-mono">{usd(item.cost_usd)}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
