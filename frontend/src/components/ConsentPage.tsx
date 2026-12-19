import { useEffect, useRef, useState, type ReactNode } from "react";
import { AuthModal } from "./AccountModal";
import { Logo } from "./ui";
import { ApiError } from "../lib/sse";
import {
  apiErrorMessage,
  decideConsent,
  fetchConsent,
  type ConsentDecision,
  type ConsentInfo,
} from "../lib/mcpOAuth";

const primary = "h-10 px-5 rounded-xl bg-brand-700 text-white text-[14px] font-semibold disabled:opacity-60";
const secondary = "h-10 px-5 rounded-xl border-[1.5px] border-line-3 hover:border-brand-400 text-ink text-[14px] font-semibold transition-colors disabled:opacity-60";

const SCOPE_LABELS: Record<string, string> = {
  "mcp:read": "Đọc và tra cứu văn bản pháp luật giao thông đường bộ",
};

const requestIdFromLocation = () => new URLSearchParams(window.location.search).get("request_id");

export function ConsentPage() {
  const [requestId] = useState(requestIdFromLocation);
  const [consent, setConsent] = useState<ConsentInfo | null>(null);
  const [needsLogin, setNeedsLogin] = useState(false);
  const [loginOpen, setLoginOpen] = useState(false);
  const [loading, setLoading] = useState(Boolean(requestId));
  const [reloadToken, setReloadToken] = useState(0);
  const [submitting, setSubmitting] = useState<ConsentDecision | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [needsReload, setNeedsReload] = useState(false);
  const submittingRef = useRef(false);
  const consentRequestRef = useRef<{ key: string; promise: Promise<ConsentInfo> } | null>(null);

  useEffect(() => {
    if (!requestId) return;
    // StrictMode chạy effect hai lượt: dùng chung một promise cho mỗi cặp request_id + lượt tải
    // để không xoay csrf_nonce hai lần; không lưu cache toàn cục.
    const key = `${reloadToken}|${requestId}`;
    const existing = consentRequestRef.current;
    const promise = existing?.key === key ? existing.promise : fetchConsent(requestId);
    consentRequestRef.current = { key, promise };
    let live = true;
    setLoading(true);
    setError(null);
    setNeedsReload(false);
    promise
      .then((info) => {
        if (!live) return;
        setConsent(info);
        setNeedsLogin(false);
      })
      .catch((err) => {
        if (!live) return;
        setConsent(null);
        if (err instanceof ApiError && err.status === 401) {
          setNeedsLogin(true);
          setLoginOpen(true);
        } else {
          setError(apiErrorMessage(err, "Không tải được yêu cầu uỷ quyền. Liên kết có thể đã hết hạn."));
        }
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [requestId, reloadToken]);

  const reloadConsent = () => {
    setNeedsReload(false);
    setLoading(true);
    setError(null);
    setReloadToken((n) => n + 1);
  };

  const decide = async (decision: ConsentDecision) => {
    if (!requestId || !consent || needsReload || submittingRef.current) return;
    submittingRef.current = true;
    setSubmitting(decision);
    setError(null);
    try {
      const result = await decideConsent(requestId, consent.csrf_nonce, decision);
      if (!result.redirect_url) throw new ApiError(500, "");
      window.location.assign(result.redirect_url);
    } catch (err) {
      submittingRef.current = false;
      setSubmitting(null);
      setError(apiErrorMessage(err, "Không gửi được quyết định. Yêu cầu có thể đã hết hạn, hãy thử lại từ ứng dụng."));
      // 403 thường do nonce đã bị lượt tải khác xoay: khoá nút quyết định để không gửi lại nonce cũ.
      if (err instanceof ApiError && err.status === 403) setNeedsReload(true);
    }
  };

  if (!requestId) {
    return (
      <ConsentShell>
        <p role="alert" className="text-ink-soft">
          Thiếu mã yêu cầu (<span className="code">request_id</span>) hợp lệ. Hãy quay lại ứng dụng và thử kết nối lại.
        </p>
      </ConsentShell>
    );
  }

  const scopes = consent ? consent.scope.split(/\s+/).filter(Boolean) : [];

  return (
    <>
      <ConsentShell>
        {loading && <p role="status" className="text-ink-mute">Đang kiểm tra yêu cầu…</p>}

        {!loading && needsLogin && (
          <>
            <p className="text-ink-soft">Đăng nhập vào tài khoản của bạn để xem và quyết định yêu cầu kết nối này.</p>
            {!loginOpen && (
              <button type="button" onClick={() => setLoginOpen(true)} className={primary}>
                Đăng nhập để tiếp tục
              </button>
            )}
            {error && <p role="alert" className="text-[13px] text-err">{error}</p>}
          </>
        )}

        {!loading && !needsLogin && !consent && error && (
          <p role="alert" className="text-ink-soft">{error}</p>
        )}

        {!loading && consent && (
          <>
            <p className="text-ink-soft">
              Ứng dụng <b className="text-ink break-words">{consent.client_name}</b> yêu cầu kết nối với tài khoản của bạn.
            </p>
            <dl className="rounded-xl border border-line bg-surface-2/60 px-3 py-2.5 flex flex-col gap-2">
              <div>
                <dt className="text-[12px] font-semibold text-ink-mute">Miền callback nhận quyền</dt>
                <dd className="code text-ink break-all">{consent.redirect_host}</dd>
              </div>
              <div>
                <dt className="text-[12px] font-semibold text-ink-mute">Quyền được cấp</dt>
                <dd className="text-ink break-words">
                  {scopes.length === 0 ? (
                    <span className="text-ink-mute">Không có quyền nào</span>
                  ) : (
                    <ul className="list-disc pl-4 flex flex-col gap-0.5">
                      {scopes.map((scope) => (
                        <li key={scope}>
                          <span className="code">{scope}</span>
                          {SCOPE_LABELS[scope] ? ` — ${SCOPE_LABELS[scope]}` : ""}
                        </li>
                      ))}
                    </ul>
                  )}
                </dd>
              </div>
            </dl>
            <p className="text-[13px] text-ink-mute">
              Ứng dụng chỉ được đọc và tra cứu Kho văn bản pháp luật giao thông đường bộ. Bạn có thể thu hồi kết nối này
              trong phần Cài đặt của tài khoản.
            </p>
            {error && <p role="alert" className="text-[13px] text-err">{error}</p>}
            {needsReload ? (
              <div className="flex flex-col gap-2 pt-1">
                <p className="text-[13px] text-ink-mute">
                  Yêu cầu có thể đã được làm mới. Tải lại để xem lại thông tin trước khi quyết định.
                </p>
                <div className="flex items-center justify-end">
                  <button type="button" onClick={reloadConsent} className={primary}>
                    Tải lại yêu cầu
                  </button>
                </div>
              </div>
            ) : (
              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => void decide("deny")}
                  disabled={submitting !== null}
                  className={secondary}
                >
                  Từ chối
                </button>
                <button
                  type="button"
                  onClick={() => void decide("allow")}
                  disabled={submitting !== null}
                  className={primary}
                >
                  Cho phép
                </button>
              </div>
            )}
          </>
        )}
      </ConsentShell>
      {needsLogin && loginOpen && (
        <AuthModal
          onClose={() => setLoginOpen(false)}
          onDone={() => {
            setLoginOpen(false);
            setNeedsLogin(false);
            setReloadToken((n) => n + 1);
          }}
        />
      )}
    </>
  );
}

function ConsentShell({ children }: { children: ReactNode }) {
  return (
    <div className="min-h-dvh w-full bg-dot-grid flex items-center justify-center p-4">
      <main className="w-full max-w-[460px] bg-surface rounded-2xl shadow-[var(--shadow-md)] border-[1.5px] border-line overflow-hidden">
        <header className="px-5 pt-5 pb-3 flex items-center gap-2.5 border-b border-line">
          <div className="w-9 h-9 shrink-0 rounded-xl bg-ink flex items-center justify-center">
            <Logo size={26} compact />
          </div>
          <div>
            <p className="text-[13px] font-semibold text-ink-mute">Trợ lý luật giao thông</p>
            <h1 className="text-[19px] font-extrabold text-ink leading-tight">Cho phép kết nối</h1>
          </div>
        </header>
        <div className="px-5 py-4 flex flex-col gap-3 text-[14px]">{children}</div>
      </main>
    </div>
  );
}
