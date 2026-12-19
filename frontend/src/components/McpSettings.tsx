import { useEffect, useRef, useState } from "react";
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

export function McpSettings({ connectionsRefreshKey = 0 }: { connectionsRefreshKey?: number }) {
  const [prefs, setPrefs] = useState<McpPreferences | null>(null);
  const [prefsLoaded, setPrefsLoaded] = useState(false);
  const [oauthOff, setOauthOff] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [connections, setConnections] = useState<OAuthConnection[] | null>(null);
  const [connectionsOff, setConnectionsOff] = useState(false);
  const [connectionsError, setConnectionsError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [revoking, setRevoking] = useState<string | null>(null);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);
  const revokingRef = useRef(false);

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
        if (err instanceof ApiError && err.status === 404) {
          setOauthOff(true);
          return;
        }
        setLoadError(apiErrorMessage(err, "Không tải được cài đặt MCP."));
      });
    return () => {
      live = false;
    };
  }, []);

  useEffect(() => {
    if (!prefsLoaded) return;
    let live = true;
    setConnections(null);
    setConnectionsError(null);
    (async () => {
      try {
        const list = await fetchOAuthConnections();
        if (!live) return;
        setConnections(list);
        setConnectionsOff(false);
      } catch (err) {
        if (!live) return;
        if (err instanceof ApiError && err.status === 404) setConnectionsOff(true);
        else setConnectionsError(apiErrorMessage(err, "Không tải được danh sách kết nối."));
      }
    })();
    return () => {
      live = false;
    };
  }, [prefsLoaded, connectionsRefreshKey]);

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
      setConnections((list) => (list ? list.filter((c) => c.grant_id !== grantId) : list));
      setNote({ ok: true, text: "Đã thu hồi kết nối OAuth MCP." });
    } catch (err) {
      setNote({ ok: false, text: apiErrorMessage(err, "Không thu hồi được kết nối.") });
    } finally {
      revokingRef.current = false;
      setRevoking(null);
    }
  };

  if (oauthOff) return null;

  return (
    <section aria-label="Cài đặt MCP" className="flex flex-col gap-3 border-t border-line pt-4">
      <h3 className="font-bold text-ink">Kết nối MCP</h3>
      {loadError && <p role="alert" className="text-[13px] text-err">{loadError}</p>}

      {prefs && (
        <div className="flex flex-col gap-1.5">
          <label className="flex items-start gap-2.5 cursor-pointer">
            <input
              type="checkbox"
              role="switch"
              className="mt-0.5 h-4 w-4 shrink-0 accent-[var(--brand-700)]"
              checked={prefs.mcp_rerank_enabled}
              aria-checked={prefs.mcp_rerank_enabled}
              disabled={saving || (!prefs.rerank_available && !prefs.mcp_rerank_enabled)}
              onChange={(e) => void toggleRerank(e.target.checked)}
            />
            <span className="text-ink-soft font-semibold">Bật xếp lại kết quả MCP bằng Jev (OpenRouter)</span>
          </label>
          {!prefs.rerank_available && (
            <p className="text-[13px] text-ink-soft">
              Máy chủ hiện không hỗ trợ xếp lại bằng Jev.
              {prefs.mcp_rerank_enabled && " Lựa chọn đã lưu sẽ có hiệu lực khi tính năng khả dụng trở lại. Bạn có thể tắt ngay."}
            </p>
          )}
          <p className="text-[13px] text-ink-mute leading-snug">
            Khi tính năng khả dụng và bạn cho phép, truy vấn tìm kiếm từ trợ lý AI bên ngoài sẽ được gửi tới OpenRouter
            để xếp lại kết quả và có thể phát sinh chi phí.
          </p>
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
            <p className="text-[13px] text-ink-mute">Chưa có kết nối OAuth MCP nào.</p>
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
                      Tạo {formatDate(connection.created_at) ?? connection.created_at}
                    </p>
                    <p className="text-[12px] text-ink-mute">
                      Hết hạn {formatDate(connection.expires_at) ?? connection.expires_at}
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
