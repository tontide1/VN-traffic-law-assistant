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
  const revokingRef = useRef(false);
  const connectionsSeqRef = useRef(0);
  const revokedIdsRef = useRef(new Set<string>());
  const claudeReturnPendingRef = useRef(false);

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
      if (!claudeReturnPendingRef.current || document.visibilityState === "hidden") return;
      claudeReturnPendingRef.current = false;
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

  if (!prefs && !loadError) return null;

  const endpoint = new URL("/mcp", window.location.origin);

  const openClaude = () => {
    claudeReturnPendingRef.current = true;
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
      <h3 className="font-bold text-ink">Kết nối MCP</h3>
      {loadError && <p role="alert" className="text-[13px] text-err">{loadError}</p>}

      {prefs && connectionsChecked && !connectionsOff && endpoint.protocol === "https:" && (
        <div className="flex flex-col gap-3 rounded-xl border border-line bg-surface-2/50 p-3">
          <div className="flex flex-col gap-1.5">
            <button
              type="button"
              onClick={openClaude}
              className="self-start h-9 px-3.5 rounded-lg bg-brand-700 text-white text-[13px] font-semibold disabled:opacity-60"
            >
              Thêm vào Claude
            </button>
            <p className="text-[13px] text-ink-soft leading-snug">
              Kiểm tra địa chỉ và tên đã điền sẵn. Chọn <b>Continue</b> → <b>Confirm and add</b> → <b>Connect</b>,
              rồi cho phép tra cứu.
            </p>
            <p className="text-[13px] text-ink-soft leading-snug">
              <b>Claude Free</b> chỉ cho phép 1 kết nối tùy chỉnh. Nếu đã dùng hết, hãy kiểm tra kết nối hiện có trong Plugins.
            </p>
          </div>

          <div className="flex flex-col gap-1.5 border-t border-line pt-3">
            <h4 className="font-semibold text-ink">Kết nối ChatGPT</h4>
            <ol className="list-decimal pl-4 flex flex-col gap-1 text-[13px] text-ink-soft">
              <li>
                Mở{" "}
                <a href="https://chatgpt.com/plugins" target="_blank" rel="noopener noreferrer"
                  className="font-semibold text-ink underline underline-offset-2">
                  Plugins trên ChatGPT
                </a>
                , chọn <b>+</b> → <b>Add custom MCP server</b>.
              </li>
              <li>
                Đặt tên <b>{MCP_CONNECTOR_NAME}</b>, dán địa chỉ bên dưới vào <b>Server URL</b> và chọn <b>OAuth</b>.
              </li>
              <li>
                Đọc cảnh báo. Nếu đồng ý, tích <b>I understand and want to continue</b>, chọn{" "}
                <b>Create as a plugin</b> rồi cấp quyền khi được hỏi.
              </li>
            </ol>
            <p className="text-[13px] text-ink-soft leading-snug">
              Nếu thấy <b>Install plugin</b>, hãy chọn để cài. Trong cuộc trò chuyện mới, gõ <b>@</b> để chọn plugin.
            </p>
            <input
              type="text"
              readOnly
              value={endpoint.href}
              aria-label="Địa chỉ MCP"
              onFocus={(e) => e.currentTarget.select()}
              className="h-9 w-full min-w-0 rounded-lg border border-line bg-surface px-2.5 code text-ink outline-none focus:border-brand-400"
            />
            <button
              type="button"
              onClick={() => void copyMcpUrl()}
              className="self-start h-8 px-3 rounded-lg border-[1.5px] border-line-3 hover:border-brand-400 text-[13px] font-semibold text-ink transition-colors"
            >
              Sao chép URL
            </button>
            {copyStatus && (
              <p role={copyStatus.ok ? "status" : "alert"} className={`text-[13px] ${copyStatus.ok ? "text-ok" : "text-err"}`}>
                {copyStatus.text}
              </p>
            )}
            <p className="text-[13px] text-ink-soft leading-snug">
              Nếu không thấy tùy chọn thêm máy chủ, hãy kiểm tra quyền của tài khoản hoặc hỏi quản trị viên.
            </p>
          </div>
        </div>
      )}

      {prefs && (
        <div className="flex items-center justify-between gap-3">
          <label className="flex min-w-0 cursor-pointer items-start gap-2.5">
            <input
              type="checkbox"
              role="switch"
              className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--brand-700)]"
              checked={prefs.mcp_rerank_enabled}
              aria-checked={prefs.mcp_rerank_enabled}
              disabled={saving || (!prefs.rerank_available && !prefs.mcp_rerank_enabled)}
              onChange={(e) => void toggleRerank(e.target.checked)}
            />
            <span className="text-ink-soft font-semibold">Xếp lại kết quả MCP bằng Jev</span>
          </label>
          {!prefs.rerank_available && (
            <span className="shrink-0 rounded-md border border-line bg-surface-2 px-2 py-0.5 text-[11px] font-semibold text-ink-mute">
              Không khả dụng
            </span>
          )}
        </div>
      )}

      {prefs && !connectionsOff && (
        <div className="flex flex-col gap-2">
          <h4 className="font-semibold text-ink">Kết nối OAuth MCP</h4>
          {connectionsError && <p role="alert" className="text-[13px] text-err">{connectionsError}</p>}
          {connections === null && !connectionsError && (
            <p className="text-[13px] text-ink-mute">Đang tải danh sách kết nối…</p>
          )}
          {connections !== null && connections.length === 0 && (
            <p className="text-[13px] text-ink-mute">Chưa có kết nối nào.</p>
          )}
          {connections !== null && connections.length > 0 && (
            <ul className="flex flex-col gap-2">
              {connections.map((connection) => (
                <li
                  key={connection.grant_id}
                  className="rounded-xl border border-line bg-surface-2/50 px-3 py-2.5 flex items-start justify-between gap-2"
                >
                  <div className="min-w-0 flex flex-col gap-0.5">
                    <p className="font-semibold text-ink break-words">{connection.client_name}</p>
                    <p className="text-[12px] text-ink-mute">
                      Tạo {formatDate(connection.created_at) ?? connection.created_at} · Hết hạn{" "}
                      {formatDate(connection.expires_at) ?? connection.expires_at}
                    </p>
                    <p className="text-[12px] text-ink-mute">
                      {connection.last_used_at
                        ? `Dùng gần nhất ${formatDate(connection.last_used_at) ?? connection.last_used_at}`
                        : "Chưa sử dụng"}
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => void revoke(connection.grant_id)}
                    disabled={revoking !== null}
                    title={`Thu hồi kết nối ${connection.client_name}`}
                    className="shrink-0 h-8 px-2.5 rounded-lg border-[1.5px] border-line-3 hover:border-brand-400 text-[13px] font-semibold text-ink transition-colors disabled:opacity-60"
                  >
                    {revoking === connection.grant_id ? "Đang thu hồi…" : "Thu hồi"}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {note && <p role="status" className={`text-[13px] ${note.ok ? "text-ok" : "text-err"}`}>{note.text}</p>}
    </section>
  );
}
