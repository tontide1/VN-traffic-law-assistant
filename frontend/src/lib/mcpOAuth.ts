// API cookie user cho luồng OAuth MCP (ngoài /api/*, xem docs/adr/0011).
import { ApiError } from "./sse";

export interface ConsentInfo {
  client_name: string;
  redirect_host: string;
  scope: string;
  csrf_nonce: string;
}

export interface McpPreferences {
  mcp_rerank_enabled: boolean;
}

export interface OAuthConnection {
  grant_id: string;
  client_name: string;
  created_at: string;
  expires_at: string;
  last_used_at: string | null;
}

export type ConsentDecision = "allow" | "deny";

export const apiErrorMessage = (err: unknown, fallback = "Không kết nối được máy chủ, hãy thử lại."): string =>
  err instanceof ApiError && err.detail ? err.detail : fallback;

async function request<T>(method: string, url: string, body?: unknown, cache?: RequestCache): Promise<T> {
  const res = await fetch(url, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache,
  });
  if (res.status === 204) return undefined as T;
  const payload = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = payload && typeof payload.detail === "string" ? payload.detail : "";
    const code = payload && typeof payload.code === "string" ? payload.code : null;
    throw new ApiError(res.status, detail, code);
  }
  return payload as T;
}

export const fetchConsent = (requestId: string) =>
  request<ConsentInfo>("GET", `/oauth/consent?request_id=${encodeURIComponent(requestId)}`, undefined, "no-store");

export const decideConsent = (requestId: string, csrfNonce: string, decision: ConsentDecision) =>
  request<{ redirect_url: string }>("POST", "/oauth/authorize", {
    request_id: requestId,
    csrf_nonce: csrfNonce,
    decision,
  });

export const fetchMcpPreferences = async (): Promise<McpPreferences> => {
  const prefs = await request<Partial<McpPreferences> | undefined>(
    "GET",
    "/oauth/account/preferences",
    undefined,
    "no-store",
  );
  return { mcp_rerank_enabled: prefs?.mcp_rerank_enabled === true };
};

export const updateMcpPreferences = async (mcp_rerank_enabled: boolean): Promise<McpPreferences> => {
  const updated = await request<Partial<McpPreferences> | undefined>(
    "PATCH",
    "/oauth/account/preferences",
    { mcp_rerank_enabled },
  );
  return {
    mcp_rerank_enabled:
      typeof updated?.mcp_rerank_enabled === "boolean" ? updated.mcp_rerank_enabled : mcp_rerank_enabled,
  };
};

export const fetchOAuthConnections = async (): Promise<OAuthConnection[]> => {
  const payload = await request<{ connections?: OAuthConnection[] } | undefined>(
    "GET",
    "/oauth/account/connections",
    undefined,
    "no-store",
  );
  return Array.isArray(payload?.connections) ? payload.connections : [];
};

export const revokeOAuthConnection = (grantId: string) =>
  request<void>("DELETE", `/oauth/account/connections/${encodeURIComponent(grantId)}`);
