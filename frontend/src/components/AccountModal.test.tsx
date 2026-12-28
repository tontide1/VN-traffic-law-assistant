// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthModal, ProfileModal, SettingsModal } from "./AccountModal";
import type { Account } from "../lib/account";

afterEach(() => {
  cleanup();
  Reflect.deleteProperty(navigator, "clipboard");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const stubFetch = () => {
  const calls: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    calls.push(String(url));
    return Promise.resolve(new Response(JSON.stringify({ email: "a@b.co", is_admin: false }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  return calls;
};

describe("form tài khoản", () => {
  // Hợp đồng: mật khẩu nhập lại là cổng chặn. Sai mà vẫn gửi thì vừa tạo tài khoản bằng mật khẩu người
  // dùng không gõ đúng, vừa mất luôn phiên đăng nhập vừa tạo.
  it("chặn đăng ký khi mật khẩu nhập lại không khớp, không gọi API", async () => {
    const calls = stubFetch();
    const done = vi.fn();
    render(<AuthModal onClose={() => {}} onDone={done} />);

    fireEvent.click(screen.getByRole("button", { name: "Chưa có tài khoản? Đăng ký" }));
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "a@b.co" } });
    fireEvent.change(screen.getByLabelText("Mật khẩu"), { target: { value: "matkhau1" } });
    fireEvent.change(screen.getByLabelText("Nhập lại mật khẩu"), { target: { value: "matkhau2" } });
    fireEvent.click(screen.getByRole("button", { name: "Đăng ký" }));

    expect(screen.getByRole("alert").textContent).toContain("không khớp");
    expect(calls).toEqual([]);
    expect(done).not.toHaveBeenCalled();
  });

  it("gửi đăng ký khi hai lần mật khẩu khớp nhau", async () => {
    const calls = stubFetch();
    const done = vi.fn();
    render(<AuthModal onClose={() => {}} onDone={done} />);

    fireEvent.click(screen.getByRole("button", { name: "Chưa có tài khoản? Đăng ký" }));
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "a@b.co" } });
    fireEvent.change(screen.getByLabelText("Mật khẩu"), { target: { value: "matkhau1" } });
    fireEvent.change(screen.getByLabelText("Nhập lại mật khẩu"), { target: { value: "matkhau1" } });
    fireEvent.click(screen.getByRole("button", { name: "Đăng ký" }));

    await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
    expect(calls).toEqual(["/api/auth/register"]);
  });

  it("ô nhập lại chỉ có ở bước đăng ký", () => {
    render(<AuthModal onClose={() => {}} onDone={() => {}} />);
    expect(screen.queryByLabelText("Nhập lại mật khẩu")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Chưa có tài khoản? Đăng ký" }));
    expect(screen.getByLabelText("Nhập lại mật khẩu")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Đã có tài khoản? Đăng nhập" }));
    expect(screen.queryByLabelText("Nhập lại mật khẩu")).toBeNull();
  });
});

const stubProfile = (saved: Account) => {
  const sent: { url: string; method: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    sent.push({ url: String(url), method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : null });
    return Promise.resolve(new Response(JSON.stringify(saved), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  return sent;
};

const account: Account = { email: "a@b.co", is_admin: false, display_name: "Tài cũ" };

describe("hồ sơ", () => {
  // Hợp đồng: hồ sơ chỉ gửi tên hiển thị (email là định danh đăng nhập) và trả tài khoản đã lưu
  // ngược lên App, để khối tài khoản ở sidebar đổi tên ngay mà không phải tải lại trang.
  it("lưu tên hiển thị mới và báo tài khoản đã lưu lên trên", async () => {
    const sent = stubProfile({ ...account, display_name: "Tài mới" });
    const onSaved = vi.fn();
    render(<ProfileModal account={account} onClose={() => {}} onSaved={onSaved} />);

    fireEvent.change(screen.getByLabelText(/Tên hiển thị/), { target: { value: "  Tài mới  " } });
    fireEvent.click(screen.getByRole("button", { name: "Lưu" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(sent).toEqual([{ url: "/api/auth/me", method: "PATCH", body: { display_name: "Tài mới" } }]);
    expect(onSaved.mock.calls[0][0]).toMatchObject({ email: "a@b.co", display_name: "Tài mới" });
  });

  // Xoá trống = trả về email, nên phải gửi được chuỗi rỗng chứ không chặn ở client.
  it("xoá trống tên hiển thị vẫn gửi lên", async () => {
    const sent = stubProfile({ ...account, display_name: null });
    const onSaved = vi.fn();
    render(<ProfileModal account={account} onClose={() => {}} onSaved={onSaved} />);

    fireEvent.change(screen.getByLabelText(/Tên hiển thị/), { target: { value: "   " } });
    fireEvent.click(screen.getByRole("button", { name: "Lưu" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(sent[0].body).toEqual({ display_name: "" });
    expect(onSaved.mock.calls[0][0].display_name).toBeNull();
  });

  // Bấm Lưu khi chưa sửa gì là một lượt ghi vô nghĩa; nút phải khoá.
  it("chưa sửa gì thì nút Lưu khoá", () => {
    stubProfile(account);
    render(<ProfileModal account={account} onClose={() => {}} onSaved={() => {}} />);
    expect((screen.getByRole("button", { name: "Lưu" }) as HTMLButtonElement).disabled).toBe(true);
  });
});

interface SentCall {
  url: string;
  method: string;
  body: unknown;
}

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const stubSettingsRoutes = (routes: Record<string, (call: SentCall) => Response | Promise<Response>>) => {
  const sent: SentCall[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const call = {
      url: String(url),
      method: init?.method ?? "GET",
      body: init?.body ? JSON.parse(String(init.body)) : null,
    };
    sent.push(call);
    const handler = routes[`${call.method} ${call.url.split("?")[0]}`];
    if (!handler) return Promise.resolve(jsonResponse({ detail: "not found" }, 404));
    return Promise.resolve(handler(call));
  });
  return sent;
};

describe("cài đặt MCP trong Cài đặt tài khoản", () => {
  const openSettings = () =>
    render(<SettingsModal account={{ email: "a@b.co", is_admin: false }} onClose={() => {}} onLogout={() => {}} />);

  // Hợp đồng: công tắc đọc/ghi /oauth/account/preferences và mỗi kết nối cùng ứng dụng
  // thu hồi độc lập qua DELETE, không đụng PATCH /api/auth/me.
  it("đọc và đổi tuỳ chọn Jev, thu hồi độc lập hai kết nối cùng client", async () => {
    const sent = stubSettingsRoutes({
      "GET /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: false, rerank_available: true }),
      "PATCH /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: true, rerank_available: true }),
      "GET /oauth/account/connections": () =>
        jsonResponse({
          connections: [
            {
              grant_id: "grant-1",
              client_name: "Claude",
              created_at: "2026-12-01T10:00:00Z",
              expires_at: "2026-12-31T10:00:00Z",
              last_used_at: null,
            },
            {
              grant_id: "grant-2",
              client_name: "Claude",
              created_at: "2026-12-02T10:00:00Z",
              expires_at: "2027-01-01T10:00:00Z",
              last_used_at: "2026-12-05T09:30:00Z",
            },
          ],
        }),
      "DELETE /oauth/account/connections/grant-1": () => new Response(null, { status: 204 }),
      "DELETE /oauth/account/connections/grant-2": () => new Response(null, { status: 204 }),
    });
    openSettings();

    const toggle = (await screen.findByRole("switch")) as HTMLInputElement;
    expect(toggle.checked).toBe(false);
    expect(screen.queryByText(/OpenRouter/)).toBeNull();
    const grants = await screen.findAllByText("Claude");
    fireEvent.click(grants[0]);
    fireEvent.click(grants[1]);
    expect(screen.getByText(/Chưa sử dụng/)).toBeTruthy();
    expect(grants).toHaveLength(2);
    expect(screen.getByText(/05\/12\/2026/)).toBeTruthy();

    fireEvent.click(toggle);
    expect(screen.getByRole("alert").textContent).toContain("OpenRouter");
    expect(sent.some(c => c.method === "PATCH")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Bật Jev" }));
    await waitFor(() => expect((screen.getByRole("switch") as HTMLInputElement).checked).toBe(true));
    expect(sent.find((c) => c.method === "PATCH" && c.url === "/oauth/account/preferences")?.body).toEqual({
      mcp_rerank_enabled: true,
    });

    fireEvent.click(screen.getAllByRole("button", { name: "Thu hồi" })[0]);
    await waitFor(() => expect(screen.getAllByText("Claude")).toHaveLength(1));
    fireEvent.click(screen.getByRole("button", { name: "Thu hồi" }));
    await waitFor(() => expect(screen.queryByText("Claude")).toBeNull());

    expect(sent.filter((c) => c.method === "DELETE").map((c) => c.url)).toEqual([
      "/oauth/account/connections/grant-1",
      "/oauth/account/connections/grant-2",
    ]);
    expect(sent.some((c) => c.url === "/api/auth/me")).toBe(false);
  });

  it("Jev không khả dụng: vẫn cho rút lựa chọn đã lưu nhưng không cho bật lại", async () => {
    stubSettingsRoutes({
      "GET /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: true, rerank_available: false }),
      "PATCH /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: false, rerank_available: false }),
      "GET /oauth/account/connections": () => jsonResponse({ connections: [] }),
    });
    openSettings();
    const toggle = (await screen.findByRole("switch")) as HTMLInputElement;
    expect(screen.queryByText("Không khả dụng")).toBeNull();
    expect(toggle.checked).toBe(true);
    fireEvent.click(toggle);
    await waitFor(() => expect(screen.queryByRole("switch")).toBeNull());
    expect(screen.getByText("Chưa có kết nối nào.")).toBeTruthy();
  });

  it("OAuth tắt (404) thì ẩn vùng MCP cả khi đang chờ lẫn sau phản hồi, không gọi danh sách kết nối", async () => {
    let resolvePrefs!: (res: Response) => void;
    const sent = stubSettingsRoutes({
      "GET /oauth/account/preferences": () =>
        new Promise<Response>((resolve) => {
          resolvePrefs = resolve;
        }),
    });
    openSettings();

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(screen.getByText("Đổi mật khẩu")).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Cài đặt MCP" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Kết nối MCP" })).toBeNull();

    await act(async () => {
      resolvePrefs(jsonResponse({ detail: "not found" }, 404));
    });
    expect(screen.queryByRole("region", { name: "Cài đặt MCP" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Kết nối MCP" })).toBeNull();
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByRole("list", { name: "Ứng dụng đã cấp quyền" })).toBeNull();
    expect(sent.some((c) => c.url.startsWith("/oauth/account/connections"))).toBe(false);
  });

  it("lỗi tải cài đặt MCP khác 404 vẫn hiện vùng và thông báo lỗi", async () => {
    stubSettingsRoutes({
      "GET /oauth/account/preferences": () => jsonResponse({ detail: "Lỗi máy chủ tạm thời" }, 500),
    });
    openSettings();

    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText("Lỗi máy chủ tạm thời")).toBeTruthy();
    expect(screen.getByRole("region", { name: "Cài đặt MCP" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Kết nối MCP" })).toBeTruthy();
  });

  it("thu hồi bị từ chối thì giữ nguyên kết nối và báo lỗi", async () => {
    stubSettingsRoutes({
      "GET /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: false }),
      "GET /oauth/account/connections": () =>
        jsonResponse({
          connections: [
            {
              grant_id: "grant-1",
              client_name: "Claude",
              created_at: "2026-12-01T10:00:00Z",
              expires_at: "2026-12-31T10:00:00Z",
              last_used_at: null,
            },
          ],
        }),
      "DELETE /oauth/account/connections/grant-1": () =>
        jsonResponse({ detail: "Không có quyền thu hồi kết nối này" }, 403),
    });
    openSettings();

    await screen.findByText("Claude");
    fireEvent.click(screen.getByRole("button", { name: "Thu hồi" }));
    expect(await screen.findByText("Không có quyền thu hồi kết nối này")).toBeTruthy();
    expect(screen.getByText("Claude")).toBeTruthy();
  });

  // Hợp đồng T11: đổi mật khẩu thu hồi toàn bộ grant OAuth, nên danh sách kết nối MCP trong hộp
  // Cài đặt phải tải lại ngay sau khi đổi mật khẩu thành công, không giữ kết nối đã bị thu hồi.
  it("đổi mật khẩu thành công thì tải lại danh sách kết nối MCP", async () => {
    let connections = [
      {
        grant_id: "grant-1",
        client_name: "Claude",
        created_at: "2026-12-01T10:00:00Z",
        expires_at: "2026-12-31T10:00:00Z",
        last_used_at: null,
      },
    ];
    let connectionReads = 0;
    const sent = stubSettingsRoutes({
      "GET /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: false }),
      "GET /oauth/account/connections": () => {
        connectionReads += 1;
        return jsonResponse({ connections });
      },
      "POST /api/auth/password": () => {
        connections = [];
        return new Response(null, { status: 204 });
      },
    });
    openSettings();

    await screen.findByText("Claude");
    expect(connectionReads).toBe(1);
    expect(screen.getByText("Đổi mật khẩu").closest("details")?.open).toBe(false);
    fireEvent.click(screen.getByText("Đổi mật khẩu"));
    fireEvent.change(screen.getByLabelText("Mật khẩu hiện tại"), { target: { value: "matkhau1" } });
    fireEvent.change(screen.getByLabelText(/Mật khẩu mới/), { target: { value: "matkhau2" } });
    fireEvent.click(screen.getByRole("button", { name: "Lưu mật khẩu mới" }));

    expect(await screen.findByText("Đã đổi mật khẩu.")).toBeTruthy();
    await waitFor(() => expect(screen.getByText("Chưa có kết nối nào.")).toBeTruthy());
    expect(connectionReads).toBe(2);
    expect(screen.queryByText("Claude")).toBeNull();
    expect(sent.filter((c) => c.method === "POST" && c.url === "/api/auth/password")).toHaveLength(1);
  });

  const connection = (grant_id: string, client_name = "Claude") => ({
    grant_id,
    client_name,
    created_at: "2026-12-01T10:00:00Z",
    expires_at: "2026-12-31T10:00:00Z",
    last_used_at: null,
  });

  const stubOrigin = (origin = "https://staging.vntrafficlawbot.app") => {
    vi.stubGlobal("location", { origin });
  };

  const stubClipboard = (writeText: (text: string) => Promise<void>) => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  };

  it("hiển thị lối tắt Claude và đủ ba bước ChatGPT trước tùy chọn xếp lại", async () => {
    stubOrigin();
    stubSettingsRoutes({
      "GET /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: false, rerank_available: true }),
      "GET /oauth/account/connections": () => jsonResponse({ connections: [] }),
    });
    openSettings();

    const claude = await screen.findByRole("button", { name: "Thêm vào Claude" });
    const guide = screen.getByRole("button", { name: "Hướng dẫn ChatGPT", expanded: false });
    expect(screen.queryByLabelText("Địa chỉ MCP")).toBeNull();
    expect(screen.queryByText(/Claude Free/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Hướng dẫn Claude" }));
    expect(screen.getByText(/Claude Free chỉ cho phép 1 kết nối tùy chỉnh/)).toBeTruthy();
    expect(screen.getByText("Confirm and add")).toBeTruthy();
    expect(screen.getByText("Connect")).toBeTruthy();
    fireEvent.click(guide);
    const url = screen.getByLabelText("Địa chỉ MCP") as HTMLInputElement;
    expect(url.value).toBe("https://staging.vntrafficlawbot.app/mcp");
    expect(screen.queryByText(/Claude Free/)).toBeNull();
    const steps = screen.getByRole("list").querySelectorAll("li");
    expect(steps).toHaveLength(3);
    const plugins = screen.getByRole("link", { name: "Plugins trên ChatGPT" });
    expect(plugins.getAttribute("href")).toBe("https://chatgpt.com/plugins");
    expect(steps[0].textContent).toContain("Add custom MCP server");
    expect(steps[1].textContent).toContain("Server URL");
    expect(steps[1].textContent).toContain("Luật giao thông Việt Nam");
    expect(steps[1].textContent).toContain("OAuth");
    expect(steps[2].textContent).toContain("xác nhận cảnh báo");
    expect(steps[2].textContent).toContain("Create as a plugin");
    expect(screen.getByText("Install plugin")).toBeTruthy();

    const toggle = screen.getByRole("switch");
    expect(claude.compareDocumentPosition(toggle) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Hướng dẫn ChatGPT", expanded: true }));
    expect(screen.queryByLabelText("Địa chỉ MCP")).toBeNull();
  });

  for (const origin of ["https://staging.vntrafficlawbot.app", "https://law.example.org"]) {
    it(`dùng đúng URL cho ChatGPT và Claude tại ${origin}`, async () => {
      stubOrigin(origin);
      stubSettingsRoutes({
        "GET /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: false, rerank_available: true }),
        "GET /oauth/account/connections": () => jsonResponse({ connections: [] }),
      });
      const open = vi.spyOn(window, "open").mockReturnValue(null);
      const writeText = vi.fn(async (_text: string) => {});
      stubClipboard(writeText);
      openSettings();

      const endpoint = `${origin}/mcp`;
      fireEvent.click(await screen.findByRole("button", { name: "Hướng dẫn ChatGPT" }));
      expect(await screen.findByDisplayValue(endpoint)).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: "Sao chép URL" }));
      expect(writeText).toHaveBeenCalledWith(endpoint);
      fireEvent.click(screen.getByRole("button", { name: "Thêm vào Claude" }));
      expect(open).toHaveBeenCalledTimes(1);
      const [href, target, features] = open.mock.calls[0];
      expect(target).toBe("_blank");
      expect(String(features)).toContain("noopener");
      const parsed = new URL(String(href));
      expect(`${parsed.origin}${parsed.pathname}`).toBe("https://claude.ai/customize/connectors");
      expect(parsed.searchParams.get("modal")).toBe("add-custom-connector");
      expect(parsed.searchParams.get("connectorName")).toBe("Luật giao thông Việt Nam");
      expect(parsed.searchParams.get("connectorUrl")).toBe(endpoint);
      expect(String(href)).toContain(`connectorName=${encodeURIComponent("Luật giao thông Việt Nam")}`);
      expect(String(href)).toContain(`connectorUrl=${encodeURIComponent(endpoint)}`);
    });
  }

  it("ẩn kết nối nhanh trên HTTP nhưng vẫn quản lý được quyền hiện có", async () => {
    stubOrigin("http://law.example.org");
    stubSettingsRoutes({
      "GET /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: false, rerank_available: true }),
      "GET /oauth/account/connections": () => jsonResponse({ connections: [connection("grant-1")] }),
    });
    openSettings();
    await screen.findByRole("button", { name: "Thu hồi" });
    expect(screen.queryByRole("button", { name: "Hướng dẫn ChatGPT" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Thêm vào Claude" })).toBeNull();
    expect(screen.queryByLabelText("Địa chỉ MCP")).toBeNull();
    expect(screen.queryByRole("button", { name: "Sao chép URL" })).toBeNull();
  });

  it("quay lại từ Claude hoặc ChatGPT chỉ tải lại quyền một lần mỗi lần mở", async () => {
    stubOrigin();
    let connections = [connection("grant-old", "Ứng dụng cũ")];
    let reads = 0;
    stubSettingsRoutes({
      "GET /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: false, rerank_available: true }),
      "GET /oauth/account/connections": () => {
        reads += 1;
        return jsonResponse({ connections });
      },
    });
    vi.spyOn(window, "open").mockReturnValue(null);
    openSettings();

    await screen.findByText("Ứng dụng cũ");
    expect(reads).toBe(1);

    connections = [];
    fireEvent.click(screen.getByRole("button", { name: "Thêm vào Claude" }));
    expect(screen.getByText("Ứng dụng cũ")).toBeTruthy();
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await waitFor(() => expect(reads).toBe(2));
    await waitFor(() => expect(screen.getByText("Chưa có kết nối nào.")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "Thu hồi" })).toBeNull();

    connections = [connection("grant-claude")];
    fireEvent.click(screen.getByRole("button", { name: "Thêm vào Claude" }));
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    await waitFor(() => expect(reads).toBe(3));
    expect(await screen.findByText("Claude")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Thu hồi" })).toBeTruthy();

    await act(async () => {
      window.dispatchEvent(new Event("focus"));
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(reads).toBe(3);
    connections = [connection("grant-chatgpt", "ChatGPT")];
    fireEvent.click(screen.getByRole("button", { name: "Hướng dẫn ChatGPT" }));
    const link = screen.getByRole("link", { name: "Plugins trên ChatGPT" });
    link.addEventListener("click", e => e.preventDefault());
    fireEvent.click(link);
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(await screen.findByText("ChatGPT")).toBeTruthy();
    expect(reads).toBe(4);
  });

  it("tải lại quyền lỗi thì báo lỗi thay vì kết luận chưa có quyền", async () => {
    stubOrigin();
    let reads = 0;
    stubSettingsRoutes({
      "GET /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: false, rerank_available: true }),
      "GET /oauth/account/connections": () => {
        reads += 1;
        return reads === 1
          ? jsonResponse({ connections: [] })
          : jsonResponse({ detail: "Không tải được quyền OAuth" }, 500);
      },
    });
    vi.spyOn(window, "open").mockReturnValue(null);
    openSettings();

    await screen.findByText("Chưa có kết nối nào.");
    fireEvent.click(screen.getByRole("button", { name: "Thêm vào Claude" }));
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });

    expect(await screen.findByText("Không tải được quyền OAuth")).toBeTruthy();
    expect(screen.queryByText("Chưa có kết nối nào.")).toBeNull();
    expect(screen.queryByRole("button", { name: "Thu hồi" })).toBeNull();
  });

  it("phản hồi đang chờ giữ quyền mới và loại quyền vừa thu hồi", async () => {
    stubOrigin();
    let reads = 0;
    let resolveStale!: (res: Response) => void;
    stubSettingsRoutes({
      "GET /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: false, rerank_available: true }),
      "GET /oauth/account/connections": () => {
        reads += 1;
        if (reads === 1) return jsonResponse({ connections: [connection("grant-1")] });
        return new Promise<Response>((resolve) => {
          resolveStale = resolve;
        });
      },
      "DELETE /oauth/account/connections/grant-1": () => new Response(null, { status: 204 }),
    });
    vi.spyOn(window, "open").mockReturnValue(null);
    openSettings();

    await screen.findByText("Claude");
    fireEvent.click(screen.getByRole("button", { name: "Thêm vào Claude" }));
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    await waitFor(() => expect(reads).toBe(2));

    fireEvent.click(screen.getByRole("button", { name: "Thu hồi" }));
    await waitFor(() => expect(screen.getByText("Chưa có kết nối nào.")).toBeTruthy());
    expect(screen.queryByText("Claude")).toBeNull();

    await act(async () => {
      resolveStale(jsonResponse({ connections: [connection("grant-1"), connection("grant-2", "Claude mới")] }));
    });
    expect(screen.getByText("Claude mới")).toBeTruthy();
    expect(screen.queryByText("Claude")).toBeNull();
    expect(screen.getByRole("button", { name: "Thu hồi" })).toBeTruthy();
  });

  it("sao chép đúng URL, báo thành công và vẫn chọn tay được khi trình duyệt chặn", async () => {
    stubOrigin();
    stubSettingsRoutes({
      "GET /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: false, rerank_available: false }),
      "GET /oauth/account/connections": () => jsonResponse({ connections: [] }),
    });
    const writeText = vi.fn(async (_text: string) => {});
    stubClipboard(writeText);
    openSettings();

    fireEvent.click(await screen.findByRole("button", { name: "Hướng dẫn ChatGPT" }));
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByText(/Jev|Không khả dụng/)).toBeNull();
    const input = (await screen.findByLabelText("Địa chỉ MCP")) as HTMLInputElement;
    expect(input.value).toBe("https://staging.vntrafficlawbot.app/mcp");
    expect(input.readOnly).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Sao chép URL" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("https://staging.vntrafficlawbot.app/mcp"));
    expect(await screen.findByText("Đã sao chép URL.")).toBeTruthy();

    writeText.mockRejectedValueOnce(new Error("blocked"));
    fireEvent.click(screen.getByRole("button", { name: "Sao chép URL" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Không sao chép tự động được");
    expect(input.value).toBe("https://staging.vntrafficlawbot.app/mcp");
    expect(input.readOnly).toBe(true);
    expect(input.disabled).toBe(false);
  });

  it("OAuth tắt (404) thì ẩn cả lối tắt Claude/ChatGPT", async () => {
    stubOrigin();
    const sent = stubSettingsRoutes({
      "GET /oauth/account/preferences": () => jsonResponse({ mcp_rerank_enabled: false, rerank_available: true }),
      "GET /oauth/account/connections": () => jsonResponse({ detail: "not found" }, 404),
    });
    openSettings();

    await screen.findByRole("switch");
    await waitFor(() => expect(sent.some((c) => c.url === "/oauth/account/connections")).toBe(true));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Thêm vào Claude" })).toBeNull());
    expect(screen.queryByText("Kết nối ChatGPT")).toBeNull();
    expect(screen.queryByRole("button", { name: "Hướng dẫn ChatGPT" })).toBeNull();
    expect(screen.queryByRole("list", { name: "Ứng dụng đã cấp quyền" })).toBeNull();
  });
});
