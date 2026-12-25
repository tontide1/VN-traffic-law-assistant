// Client HTTP của ứng dụng quản trị (ticket p9-02). Phiên quản trị là cookie riêng đặt
// `path=/api/admin`, nên mọi call ở đây nằm dưới tiền tố đó; app **không** dùng `/api/auth/me`.

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
  ) {
    super(`HTTP ${status}: ${detail}`);
  }
}

const SAFE_METHODS = new Set(["GET", "HEAD"]);
let onExpired: (() => void) | null = null;

/** 401 ở bất kỳ call nào = phiên 8 giờ đã hết ⇒ ứng dụng tự về màn đăng nhập. */
export const setSessionExpiredHandler = (fn: (() => void) | null) => {
  onExpired = fn;
};

export async function checkResponse(res: Response, expireOn401 = true): Promise<void> {
  if (res.ok) return;
  const payload: unknown = await res.json().catch(() => null);
  const detail =
    typeof payload === "object" && payload !== null && "detail" in payload && typeof payload.detail === "string"
      ? payload.detail
      : "";
  if (res.status === 401 && expireOn401) onExpired?.();
  throw new ApiError(res.status, detail);
}

export async function call<T>(
  method: string,
  url: string,
  body?: unknown,
  options: { expireOn401?: boolean } = {},
): Promise<T> {
  const headers: Record<string, string> = {};
  if (!SAFE_METHODS.has(method)) {
    // Backend coi header này là dấu hiệu CSRF cho mọi lệnh ghi của /api/admin (thiếu ⇒ 403).
    headers["X-Requested-With"] = "XMLHttpRequest";
    if (body !== undefined) headers["Content-Type"] = "application/json";
  }
  const res = await fetch(url, {
    method,
    headers: Object.keys(headers).length ? headers : undefined,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  await checkResponse(res, options.expireOn401);
  const payload: unknown = await res.json().catch(() => null);
  // 200 mà body rỗng/không parse được là lỗi máy chủ: trả `null` dưới kiểu `T` thì chỗ dùng
  // (`session.email`) nổ ở xa nguồn lỗi. 204 không có body nên không phải lỗi.
  if (payload === null && res.status !== 204) throw new ApiError(res.status, "");
  return payload as T;
}
