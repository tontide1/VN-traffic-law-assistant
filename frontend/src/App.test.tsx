// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";

afterEach(() => {
  cleanup();
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
});

/** Khách chưa đăng nhập: `/api/auth/me` 401 là đủ để App render xong. */
const mount = (hash = "#chat") => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response("{}", { status: 401 })));
  Element.prototype.scrollIntoView = () => {};
  localStorage.setItem("tlc.sidebar", "1");
  window.history.replaceState(null, "", `/${hash}`);
  return render(<App />);
};

describe("khung ứng dụng chat", () => {
  it("phân biệt lỗi tải danh sách với lịch sử trống và cho tải lại", async () => {
    let failed = true;
    vi.stubGlobal("fetch", async (url: string) => {
      if (url === "/api/auth/me") return Response.json({ email: "user@example.org" });
      if (url === "/api/conversations" && !failed) {
        return Response.json([{ id: 9, title: "Lịch sử đã lưu", updated_at: new Date().toISOString() }]);
      }
      return new Response("{}", { status: 503 });
    });
    render(<App />);
    expect((await screen.findByRole("alert")).textContent).toContain("Không tải được lịch sử");
    failed = false;
    fireEvent.click(screen.getByText("Thử lại"));
    expect(await screen.findByText("Lịch sử đã lưu")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("cho thử lại lịch sử, giữ nháp từng hội thoại và báo lỗi đăng xuất", async () => {
    let failed = true;
    Element.prototype.scrollIntoView = () => {};
    vi.stubGlobal("fetch", async (url: string) => {
      if (url === "/api/auth/me") return Response.json({ id: 1, email: "test@example.org" });
      if (url === "/api/conversations") return Response.json([1, 2].map(id => ({
        id, title: `Hội thoại ${id}`, updated_at: new Date().toISOString(),
      })));
      if (url.startsWith("/api/conversations/") && !failed) return Response.json([]);
      return new Response("{}", { status: 503 });
    });
    render(<App />);
    fireEvent.click(await screen.findByText("Hội thoại 1"));
    expect((await screen.findByRole("alert")).textContent).toContain("Không tải được hội thoại");
    failed = false;
    fireEvent.click(screen.getByText("Thử lại"));
    fireEvent.change(await screen.findByRole("textbox"), { target: { value: "Nháp A" } });
    fireEvent.click(screen.getByText("Hội thoại 2"));
    expect((await screen.findByRole("textbox") as HTMLTextAreaElement).value).toBe("");
    fireEvent.click(screen.getByText("Hội thoại 1"));
    expect((await screen.findByRole("textbox") as HTMLTextAreaElement).value).toBe("Nháp A");
    fireEvent.click(screen.getByText("test@example.org"));
    fireEvent.click(screen.getByText("Đăng xuất"));
    expect((await screen.findByRole("alert")).textContent).toContain("Chưa đăng xuất");
    expect(screen.getByText("test@example.org")).toBeTruthy();
  });

  it("thanh bên desktop thu gọn thì inert, mở lại thì bỏ inert", () => {
    // jsdom không cài đặt hành vi của `inert` (focus vẫn vào được), nên ca này chỉ
    // canh đúng thuộc tính: đó là cơ chế duy nhất chặn bàn phím khi sidebar co về w-0.
    const { container } = mount();
    const wrapper = () => container.querySelector("main")!.previousElementSibling as HTMLElement;

    expect(wrapper().getAttribute("inert")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Ẩn thanh bên" }));
    expect(wrapper().getAttribute("inert")).toBe("");
    expect(wrapper().getAttribute("aria-hidden")).toBe("true");

    fireEvent.click(screen.getByRole("button", { name: "Hiện thanh bên" }));
    expect(wrapper().getAttribute("inert")).toBeNull();
    expect(wrapper().getAttribute("aria-hidden")).toBe("false");
  });

  it("lần đầu vào / hiện Landing Page, bấm Bắt đầu trò chuyện vào Webchat và F5 giữ nguyên Webchat + bản nháp", () => {
    const first = mount("");
    expect(screen.getByRole("heading", { name: /Tra cứu luật giao thông/i })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Bắt đầu trò chuyện/i }));

    const box = screen.getByRole("textbox", { name: "Câu hỏi" }) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "Vượt đèn đỏ phạt bao nhiêu?" } });
    expect(window.location.hash).toBe("#chat");

    // Giả lập F5: unmount và mount lại mà không xoá storage/hash
    first.unmount();
    render(<App />);
    expect(screen.queryByRole("button", { name: /Bắt đầu trò chuyện/i })).toBeNull();
    const restoredBox = screen.getByRole("textbox", { name: "Câu hỏi" }) as HTMLTextAreaElement;
    expect(restoredBox.value).toBe("Vượt đèn đỏ phạt bao nhiêu?");
  });
});
