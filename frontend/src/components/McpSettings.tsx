import { ChevronDown, Copy, Info } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { formatDate } from "../lib/format";
import { ApiError } from "../lib/sse";
import {
  apiErrorMessage,
  fetchMcpPreferences,
  fetchOAuthConnections,
  revokeOAuthConnection,
  updateMcpPreferences,
  type McpPreferences,
  type OAuthConnection,
} from "../lib/mcpOAuth";

const MCP_CONNECTOR_NAME = "Luật giao thông Việt Nam";

const claudeConnectorUrl = (url: string) =>
  "https://claude.ai/customize/connectors?modal=add-custom-connector" +
  `&connectorName=${encodeURIComponent(MCP_CONNECTOR_NAME)}` +
  `&connectorUrl=${encodeURIComponent(url)}`;

export function McpSettings({ connectionsRefreshKey = 0 }: { connectionsRefreshKey?: number }) {
  const [prefs, setPrefs] = useState<McpPreferences | null>(null);
  const [prefsLoaded, setPrefsLoaded] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [connections, setConnections] = useState<OAuthConnection[] | null>(null);
  const [connectionsChecked, setConnectionsChecked] = useState(false);
  const [connectionsOff, setConnectionsOff] = useState(false);
  const [connectionsError, setConnectionsError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [revoking, setRevoking] = useState<string | null>(null);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const [copyStatus, setCopyStatus] = useState<{ ok: boolean; text: string } | null>(null);
  const [guide, setGuide] = useState<"claude" | "chatgpt" | null>(null);
  const revokingRef = useRef(false);
  const connectionsSeqRef = useRef(0);
  const revokedIdsRef = useRef(new Set<string>());
  const connectorPending = useRef(false);
  const [confirmJev, setConfirmJev] = useState(false);

  useEffect(() => {
    let live = true;
    fetchMcpPreferences()
      .then((loadedPrefs) => {
        if (!live) return;
        setPrefs(loadedPrefs);
        setPrefsLoaded(true);
      })
      .catch((err) => {
        if (!live) return;
        if (err instanceof ApiError && err.status === 404) return;
        setLoadError(apiErrorMessage(err, "Không tải được cài đặt MCP."));
      });
    return () => {
      live = false;
    };
  }, []);

  const loadConnections = useCallback(async () => {
    const seq = ++connectionsSeqRef.current;
    setConnectionsError(null);
    try {
      const list = await fetchOAuthConnections();
      if (seq !== connectionsSeqRef.current) return;
      setConnections(list.filter((c) => !revokedIdsRef.current.has(c.grant_id)));
      setConnectionsOff(false);
      setConnectionsChecked(true);
    } catch (err) {
      if (seq !== connectionsSeqRef.current) return;
      setConnections(null);
      if (err instanceof ApiError && err.status === 404) setConnectionsOff(true);
      else setConnectionsError(apiErrorMessage(err, "Không tải được danh sách kết nối."));
      setConnectionsChecked(true);
    }
  }, []);

  useEffect(() => {
    if (!prefsLoaded) return;
    void loadConnections();
  }, [prefsLoaded, connectionsRefreshKey, loadConnections]);

  useEffect(
    () => () => {
      // Vô hiệu phản hồi đang chờ khi gỡ component để không ghi state cũ.
      connectionsSeqRef.current += 1;
    },
    [],
  );

  useEffect(() => {
    const reloadIfReturned = () => {
      if (!connectorPending.current || document.visibilityState === "hidden") return;
      connectorPending.current = false;
      void loadConnections();
    };
    const onVisibilityChange = () => {
      if (document.visibilityState === "visible") reloadIfReturned();
    };
    window.addEventListener("focus", reloadIfReturned);
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      window.removeEventListener("focus", reloadIfReturned);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [loadConnections]);

  const toggleRerank = async (next: boolean) => {
    if (saving || !prefs) return;
    setSaving(true);
    setNote(null);
    try {
      const updated = await updateMcpPreferences(next);
      setPrefs(updated);
      setNote({ ok: true, text: "Đã lưu lựa chọn xếp lại kết quả MCP." });
    } catch (err) {
      setNote({ ok: false, text: apiErrorMessage(err, "Không lưu được cài đặt MCP.") });
    } finally {
      setSaving(false);
    }
  };

  const revoke = async (grantId: string) => {
    if (revokingRef.current) return;
    revokingRef.current = true;
    setRevoking(grantId);
    setNote(null);
    try {
      await revokeOAuthConnection(grantId);
      // Lượt tải đang chờ có thể chứa cả quyền mới, chỉ loại quyền đã thu hồi.
      revokedIdsRef.current.add(grantId);
      setConnections((list) => (list ? list.filter((c) => c.grant_id !== grantId) : list));
      setNote({ ok: true, text: "Đã thu hồi kết nối OAuth MCP." });
    } catch (err) {
      setNote({ ok: false, text: apiErrorMessage(err, "Không thu hồi được kết nối.") });
    } finally {
      revokingRef.current = false;
      setRevoking(null);
    }
  };

  const showRerank = prefs && (prefs.rerank_available || prefs.mcp_rerank_enabled);
  if ((!prefs && !loadError) || (connectionsOff && !showRerank)) return null;

  const endpoint = new URL("/mcp", window.location.origin);

  const openClaude = () => {
    connectorPending.current = true;
    window.open(claudeConnectorUrl(endpoint.href), "_blank", "noopener,noreferrer");
  };

  const copyMcpUrl = async () => {
    try {
      if (!navigator.clipboard) throw new Error("clipboard_unavailable");
      await navigator.clipboard.writeText(endpoint.href);
      setCopyStatus({ ok: true, text: "Đã sao chép URL." });
    } catch {
      setCopyStatus({
        ok: false,
        text: "Không sao chép tự động được. Hãy chọn và sao chép địa chỉ bằng tay.",
      });
    }
  };

  return (
    <section aria-label="Cài đặt MCP" className="flex flex-col gap-3 border-t border-line pt-4">
      <h3 className="text-[16px] font-bold text-ink">Kết nối MCP</h3>
      {loadError && <p role="alert" className="text-[13px] text-err">{loadError}</p>}

      {prefs && connectionsChecked && !connectionsOff && endpoint.protocol === "https:" && (
        <div className="flex flex-col gap-2">
          <div className="grid grid-cols-[repeat(auto-fit,minmax(min(148px,100%),1fr))] gap-2">
            <div className="flex rounded-lg bg-brand-700 text-white">
              <button type="button" onClick={openClaude}
                className="flex-1 min-h-10 text-[13px] font-semibold rounded-l-lg hover:bg-white/10">
                Thêm vào Claude
              </button>
              <button type="button" aria-label="Hướng dẫn Claude" title="Hướng dẫn Claude"
                aria-expanded={guide === "claude"}
                onClick={() => setGuide(guide === "claude" ? null : "claude")}
                className="grid w-9 place-items-center border-l border-white/30 rounded-r-lg hover:bg-white/10 aria-expanded:bg-white/15">
                <Info className="size-4" aria-hidden />
              </button>
            </div>
            <button
              type="button"
              aria-expanded={guide === "chatgpt"}
              onClick={() => { setGuide(guide === "chatgpt" ? null : "chatgpt"); setCopyStatus(null); }}
              className="flex min-h-10 items-center justify-center gap-1 rounded-lg border border-line-2 text-ink text-[13px] font-semibold hover:bg-surface-2 aria-expanded:bg-surface-2"
            >
              Hướng dẫn ChatGPT <ChevronDown className={`size-4 ${guide === "chatgpt" ? "rotate-180" : ""}`} aria-hidden />
            </button>
          </div>

          {guide === "claude" && (
            <div className="rounded-xl bg-surface-2 p-3 text-[13px] text-ink-soft">
              <p><b>Continue</b> → <b>Confirm and add</b> → <b>Connect</b> → Cho phép.</p>
              <p className="mt-1">Claude Free chỉ cho phép 1 kết nối tùy chỉnh.</p>
            </div>
          )}
          {guide === "chatgpt" && (
            <div className="flex flex-col gap-2 rounded-xl bg-surface-2 p-3 text-[13px] text-ink-soft">
              <ol className="list-decimal pl-4 flex flex-col gap-1.5">
                <li>
                  <a href="https://chatgpt.com/plugins" target="_blank" rel="noopener noreferrer"
                    onClick={() => { connectorPending.current = true; }}
                    className="font-semibold text-ink underline underline-offset-2">Plugins trên ChatGPT</a>
                  {" → + → "}<b>Add custom MCP server</b>
                </li>
                <li>Tên: <b>{MCP_CONNECTOR_NAME}</b>. Dán URL vào <b>Server URL</b>, chọn <b>OAuth</b>.</li>
                <li>Đọc và xác nhận cảnh báo → <b>Create as a plugin</b> → cấp quyền.</li>
              </ol>
              <p>Chọn <b>Install plugin</b> nếu có. Gõ <b>@</b> để dùng trong chat.</p>
              <div className="flex items-center rounded-lg border border-line bg-surface focus-within:border-brand-400">
                <input
                  type="text"
                  readOnly
                  value={endpoint.href}
                  aria-label="Địa chỉ MCP"
                  onFocus={(e) => e.currentTarget.select()}
                  className="h-10 flex-1 min-w-0 px-2.5 code bg-transparent text-ink outline-none"
                />
                <button
                  type="button"
                  aria-label="Sao chép URL"
                  title="Sao chép URL"
                  onClick={() => void copyMcpUrl()}
                  className="grid size-10 shrink-0 place-items-center rounded-lg text-ink-soft hover:bg-brand-100"
                >
                  <Copy className="size-4" aria-hidden />
                </button>
              </div>
              {copyStatus && (
                <p role={copyStatus.ok ? "status" : "alert"} className={copyStatus.ok ? "text-ok" : "text-err"}>
                  {copyStatus.text}
                </p>
              )}
            </div>
          )}
        </div>
      )}

      {prefs && !connectionsOff && (
        <div className="flex flex-col gap-2">
          {connectionsError && <p role="alert" className="text-[13px] text-err">{connectionsError}</p>}
          {connections === null && !connectionsError && (
            <p className="text-[13px] text-ink-mute">Đang tải danh sách kết nối…</p>
          )}
          {connections !== null && connections.length === 0 && (
            <p className="text-[13px] text-ink-mute">Chưa có kết nối nào.</p>
          )}
          {connections !== null && connections.length > 0 && (
            <ul aria-label="Ứng dụng đã cấp quyền" className="divide-y divide-line rounded-xl bg-surface-2 px-3">
              {connections.map((connection) => (
                <li
                  key={connection.grant_id}
                  className="py-2.5 flex items-center justify-between gap-2"
                >
                  <details className="group min-w-0 flex-1">
                    <summary className="cursor-pointer list-none [&::-webkit-details-marker]:hidden">
                      <span className="flex items-center gap-1 font-semibold text-ink">
                        <span className="[overflow-wrap:anywhere]">{connection.client_name}</span>
                        <ChevronDown className="size-3.5 shrink-0 text-ink-mute group-open:rotate-180" aria-hidden />
                      </span>
                      <span className="text-[12px] text-ink-mute">Hết hạn {formatDate(connection.expires_at) ?? connection.expires_at}</span>
                    </summary>
                    <p className="text-[12px] text-ink-mute">Tạo {formatDate(connection.created_at) ?? connection.created_at}</p>
                    <p className="text-[12px] text-ink-mute">
                      {connection.last_used_at
                        ? `Dùng gần nhất ${formatDate(connection.last_used_at) ?? connection.last_used_at}`
                        : "Chưa sử dụng"}
                    </p>
                  </details>
                  <button
                    type="button"
                    onClick={() => void revoke(connection.grant_id)}
                    disabled={revoking !== null}
                    title={`Thu hồi kết nối ${connection.client_name}`}
                    className="shrink-0 h-9 px-2 rounded-lg hover:bg-surface text-[13px] font-semibold text-err disabled:opacity-60"
                  >
                    {revoking === connection.grant_id ? "Đang thu hồi…" : "Thu hồi"}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {showRerank && (
        <label className="flex items-center gap-2 text-[13px] text-ink-soft min-h-9">
          <span className="mr-auto font-medium">{prefs.rerank_available ? "Xếp lại kết quả bằng Jev" : "Đã bật Jev khi khả dụng"}</span>
          <input
            type="checkbox"
            role="switch"
            className="h-5 w-9 shrink-0 appearance-none rounded-full bg-ink-faint p-0.5 before:block before:size-4 before:rounded-full before:bg-white checked:bg-brand-700 checked:before:translate-x-4 disabled:opacity-40 enabled:cursor-pointer focus-visible:outline-2 focus-visible:outline-brand-400 focus-visible:outline-offset-2"
            checked={prefs.mcp_rerank_enabled}
            aria-checked={prefs.mcp_rerank_enabled}
            disabled={saving}
            onChange={(e) => e.target.checked ? setConfirmJev(true) : void toggleRerank(false)}
          />
        </label>
      )}
      {confirmJev && (
        <div className="rounded-xl bg-surface-2 p-3 text-[13px]">
          <p role="alert">Bật Jev sẽ gửi truy vấn MCP đến OpenRouter để xếp lại kết quả.</p>
          <div className="mt-2 flex justify-end gap-2">
            <button type="button" className="px-3 py-2" onClick={() => setConfirmJev(false)}>Huỷ</button>
            <button type="button" className="rounded-lg bg-brand-700 px-3 py-2 text-white" onClick={() => {
              setConfirmJev(false);
              void toggleRerank(true);
            }}>Bật Jev</button>
          </div>
        </div>
      )}
      {note && <p role="status" className={`text-[13px] ${note.ok ? "text-ok" : "text-err"}`}>{note.text}</p>}
    </section>
  );
}
