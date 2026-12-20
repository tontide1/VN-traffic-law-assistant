// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { ConsentPage } from "./ConsentPage";

afterEach(() => {
  cleanup();
  localStorage.removeItem("tlc.theme");
  delete document.documentElement.dataset.theme;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.history.replaceState({}, "", "/");
});

interface Call {
  url: string;
  method: string;
  body: unknown;
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const stubFetch = (routes: Record<string, (call: Call) => Response | Promise<Response>>) => {
  const calls: Call[] = [];
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    const call = { url, method, body };
    calls.push(call);
    const handler = routes[`${method} ${url.split("?")[0]}`];
    if (!handler) return Promise.resolve(json({ detail: "not found" }, 404));
    return Promise.resolve(handler(call));
  });
  return calls;
};

const consent = {
  client_name: "Claude <img src=x onerror=alert(1)>",
  redirect_host: "claude.ai",
  scope: "mcp:read",
  csrf_nonce: "csrf-nonce-1",
};

describe("màn hình Cho phép kết nối MCP", () => {
  // Hợp đồng: chưa đăng nhập thì đăng nhập xong phải quay lại đúng request_id mờ;
  // không đọc tham số URL quay lại tuỳ ý, dữ liệu client tự khai phải được escape.
  it("đăng nhập rồi tiếp tục bằng request_id mờ, hiển thị an toàn và cho phép", async () => {
    window.history.replaceState({}, "", "/mcp-consent?request_id=req-opaque-123&return=https%3A%2F%2Fevil.example%2F");
    const callback = "https://claude.ai/callback?code=code-1&state=original-state";
    let consentReads = 0;
    const calls = stubFetch({
      "GET /oauth/consent": () => {
        consentReads += 1;
        return consentReads === 1 ? json({ detail: "Chưa đăng nhập" }, 401) : json(consent);
      },
      "POST /api/auth/login": () => json({ email: "a@b.co", is_admin: false }),
      "POST /oauth/authorize": () => json({ redirect_url: callback }),
    });

    localStorage.setItem("tlc.theme", "dark");
    const { container } = render(<App />);
    expect(document.documentElement.dataset.theme).toBe("dark");
    fireEvent.change(await screen.findByLabelText("Email"), { target: { value: "a@b.co" } });
    fireEvent.change(screen.getByLabelText("Mật khẩu"), { target: { value: "matkhau1" } });
    fireEvent.click(screen.getByRole("button", { name: "Đăng nhập" }));

    await screen.findByText(/Claude <img/);
    expect(screen.getByText("claude.ai")).toBeTruthy();
    expect(screen.getByText("mcp:read")).toBeTruthy();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("script")).toBeNull();

    const consentCalls = calls.filter((c) => c.method === "GET" && c.url.startsWith("/oauth/consent"));
    expect(consentCalls.map((c) => c.url)).toEqual([
      "/oauth/consent?request_id=req-opaque-123",
      "/oauth/consent?request_id=req-opaque-123",
    ]);
    expect(calls.some((c) => c.url.includes("evil.example"))).toBe(false);

    const assign = vi.fn();
    vi.stubGlobal("location", { assign });
    fireEvent.click(screen.getByRole("button", { name: "Cho phép" }));

    await waitFor(() => expect(assign).toHaveBeenCalledWith(callback));
    expect(calls.at(-1)).toEqual({
      url: "/oauth/authorize",
      method: "POST",
      body: { request_id: "req-opaque-123", csrf_nonce: "csrf-nonce-1", decision: "allow" },
    });
  });

  it("từ chối gửi decision deny đúng một lần và chuyển hướng về callback của máy chủ", async () => {
    window.history.replaceState({}, "", "/mcp-consent?request_id=req-deny");
    const callback = "https://client.example/cb?error=access_denied&state=s1";
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const calls = stubFetch({
      "GET /oauth/consent": () => json({ ...consent, client_name: "ChatGPT", redirect_host: "chatgpt.com" }),
      "POST /oauth/authorize": async () => {
        await gate;
        return json({ redirect_url: callback });
      },
    });
    render(<ConsentPage />);
    const deny = await screen.findByRole("button", { name: "Từ chối" });
    const assign = vi.fn();
    vi.stubGlobal("location", { assign });
    fireEvent.click(deny);
    fireEvent.click(deny);

    expect(calls.filter((c) => c.method === "POST")).toHaveLength(1);
    release();
    await waitFor(() => expect(assign).toHaveBeenCalledWith(callback));
    expect(calls.filter((c) => c.method === "POST")).toEqual([
      {
        url: "/oauth/authorize",
        method: "POST",
        body: { request_id: "req-deny", csrf_nonce: "csrf-nonce-1", decision: "deny" },
      },
    ]);
  });

  // Chỉ nhận request_id mờ trên URL /mcp-consent; thiếu mã thì không gọi API và không tự quay lại URL lạ.
  it("thiếu request_id thì báo lỗi, không gọi API", () => {
    window.history.replaceState({}, "", "/mcp-consent?return=https%3A%2F%2Fevil.example%2F");
    const calls = stubFetch({});
    render(<App />);
    expect(screen.getByRole("alert").textContent).toContain("request_id");
    expect(calls).toEqual([]);
  });

  it("yêu cầu consent đã hết hạn thì báo lỗi và không hiện nút quyết định", async () => {
    window.history.replaceState({}, "", "/mcp-consent?request_id=req-gone");
    const calls = stubFetch({
      "GET /oauth/consent": () => json({ detail: "Yêu cầu uỷ quyền đã hết hạn" }, 410),
    });

    render(<ConsentPage />);
    expect((await screen.findByRole("alert")).textContent).toContain("hết hạn");
    expect(screen.queryByRole("button", { name: "Cho phép" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Từ chối" })).toBeNull();
    expect(calls).toHaveLength(1);
  });

  it.each([403, 410])("máy chủ từ chối quyết định (%i) thì báo lỗi và không chuyển hướng", async (status) => {
    window.history.replaceState({}, "", "/mcp-consent?request_id=req-expired");
    stubFetch({
      "GET /oauth/consent": () => json({ ...consent, client_name: "Claude", redirect_host: "claude.ai" }),
      "POST /oauth/authorize": () => json({ detail: "Yêu cầu đã hết hạn hoặc đã được xử lý" }, status),
    });

    render(<ConsentPage />);
    const allow = await screen.findByRole("button", { name: "Cho phép" });
    const assign = vi.fn();
    vi.stubGlobal("location", { assign });
    fireEvent.click(allow);
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("hết hạn");
    expect(assign).not.toHaveBeenCalled();
  });

  // Hợp đồng: StrictMode chạy effect hai lượt, nhưng GET /oauth/consent xoay csrf_nonce mỗi lần.
  // Chỉ được tải một lần cho mỗi request + lượt tải để nonce gửi quyết định đúng là nonce mới nhất.
  it("StrictMode chỉ tải consent một lần cho mỗi request để không xoay csrf_nonce", async () => {
    window.history.replaceState({}, "", "/mcp-consent?request_id=req-strict");
    let issued = 0;
    const callback = "https://claude.ai/cb?code=strict-1&state=s";
    const calls = stubFetch({
      "GET /oauth/consent": () => {
        issued += 1;
        return json({ ...consent, client_name: "Claude", redirect_host: "claude.ai", csrf_nonce: `nonce-${issued}` });
      },
      "POST /oauth/authorize": () => json({ redirect_url: callback }),
    });

    render(
      <StrictMode>
        <ConsentPage />
      </StrictMode>,
    );
    const allow = await screen.findByRole("button", { name: "Cho phép" });
    expect(calls.filter((c) => c.method === "GET")).toHaveLength(1);
    expect(issued).toBe(1);

    const assign = vi.fn();
    vi.stubGlobal("location", { assign });
    fireEvent.click(allow);
    await waitFor(() => expect(assign).toHaveBeenCalledWith(callback));
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      request_id: "req-strict",
      csrf_nonce: "nonce-1",
      decision: "allow",
    });
  });

  // Hợp đồng: 403 vì nonce cũ không được thử lại vô hạn hay tự gửi lại quyết định; người dùng phải
  // bấm tải lại để nhận nonce mới rồi tự quyết định.
  it("403 do nonce cũ thì khoá nút quyết định, chỉ tải lại khi người dùng bấm rồi mới gửi lại", async () => {
    window.history.replaceState({}, "", "/mcp-consent?request_id=req-stale");
    const callback = "https://claude.ai/cb?code=fresh-1&state=s";
    let consentReads = 0;
    const calls = stubFetch({
      "GET /oauth/consent": () => {
        consentReads += 1;
        return json({ ...consent, client_name: "Claude", redirect_host: "claude.ai", csrf_nonce: `nonce-${consentReads}` });
      },
      "POST /oauth/authorize": (call) => {
        const body = call.body as { csrf_nonce: string };
        return body.csrf_nonce === "nonce-1"
          ? json({ detail: "Không thể tiếp tục yêu cầu uỷ quyền này" }, 403)
          : json({ redirect_url: callback });
      },
    });

    render(<ConsentPage />);
    const assign = vi.fn();
    vi.stubGlobal("location", { assign });
    fireEvent.click(await screen.findByRole("button", { name: "Cho phép" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Không thể tiếp tục");

    const posts = () => calls.filter((c) => c.method === "POST");
    const gets = () => calls.filter((c) => c.method === "GET");
    expect(posts()).toHaveLength(1);
    expect(gets()).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Cho phép" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Từ chối" })).toBeNull();
    expect(screen.getByRole("button", { name: "Tải lại yêu cầu" })).toBeTruthy();
    expect(assign).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Tải lại yêu cầu" }));
    const allow = await screen.findByRole("button", { name: "Cho phép" });
    expect(gets()).toHaveLength(2);
    expect(posts()).toHaveLength(1);
    expect(assign).not.toHaveBeenCalled();

    fireEvent.click(allow);
    await waitFor(() => expect(assign).toHaveBeenCalledWith(callback));
    expect(posts().map((c) => c.body)).toEqual([
      { request_id: "req-stale", csrf_nonce: "nonce-1", decision: "allow" },
      { request_id: "req-stale", csrf_nonce: "nonce-2", decision: "allow" },
    ]);
  });
});
