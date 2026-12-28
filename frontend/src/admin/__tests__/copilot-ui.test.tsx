// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AdminApp } from "../AdminApp";

interface FetchCall {
  method: string;
  url: string;
  body: unknown;
}

const jsonRes = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

const makeSchedule = (enabled = true, intervalDays = 30) => ({
  enabled,
  interval_days: intervalDays,
  last_run_at: "2026-12-01T00:00:00Z",
  next_run_at: enabled ? "2026-12-31T00:00:00Z" : null,
  last_status: "completed",
  last_summary: {},
  updated_at: "2026-12-01T00:00:00Z",
});

const makeOverview = (opts?: {
  enabled?: boolean;
  latestStatus?: "up_to_date" | "outdated" | null;
  acked?: boolean;
  activeJob?: Record<string, unknown> | null;
}) => ({
  documents: [
    {
      doc_id: "168/2024/NĐ-CP",
      number: "168/2024/NĐ-CP",
      title: "Nghị định xử phạt vi phạm hành chính về trật tự an toàn giao thông",
      corpus_status: "in-force",
      effective: "2025-01-01",
      loaded: true,
      latest_check: opts?.latestStatus
        ? {
            id: 42,
            doc_id: "168/2024/NĐ-CP",
            provision_ref: null,
            trigger_kind: "manual",
            status: opts.latestStatus,
            summary:
              opts.latestStatus === "outdated"
                ? "Phát hiện Nghị định 99/2026/NĐ-CP sửa đổi một số điều."
                : "Văn bản đang còn hiệu lực.",
            amending_docs:
              opts.latestStatus === "outdated"
                ? [
                    {
                      doc_number: "99/2026/NĐ-CP",
                      title: "Nghị định sửa đổi bổ sung",
                      effective_on: "2026-06-01",
                      url: "https://vanban.chinhphu.vn/99-2026",
                      note: "Sửa đổi Điều 7",
                    },
                  ]
                : [],
            sources: [
              {
                url: "https://vanban.chinhphu.vn/99-2026",
                title: "Cổng thông tin Chính phủ",
                snippet: "Sửa đổi bổ sung Nghị định 168/2024/NĐ-CP",
                domain: "vanban.chinhphu.vn",
              },
            ],
            cost_usd: 0.0002,
            checked_at: "2026-12-28T10:00:00Z",
            completed_at: "2026-12-28T10:00:05Z",
            acknowledged_at: opts.acked ? "2026-12-28T10:05:00Z" : null,
          }
        : null,
    },
  ],
  schedule: makeSchedule(opts?.enabled ?? true, 30),
  active_job: opts?.activeJob ?? null,
});

function setupMockFetch(overrides?: {
  onCompanion?: (body: unknown) => unknown;
}) {
  const calls: FetchCall[] = [];
  let scheduleEnabled = true;
  let latestStatus: "up_to_date" | "outdated" | null = null;
  let acked = false;
  let activeJob: Record<string, unknown> | null = null;

  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const method = (init?.method ?? "GET").toUpperCase();
    let parsedBody: unknown = undefined;
    if (typeof init?.body === "string") {
      try {
        parsedBody = JSON.parse(init.body);
      } catch {
        parsedBody = init.body;
      }
    }
    calls.push({ method, url, body: parsedBody });

    if (url.endsWith("/api/admin/session")) {
      return jsonRes({ email: "admin@example.com", role: "super_admin" });
    }
    if (url.includes("/api/admin/stats/daily")) {
      return jsonRes({
        days: [],
        totals: {
          turns: 12,
          cost_usd: 0.01,
          guests: 2,
          accounts: 3,
          by_status: { answer: 12, answer_warning: 0, error: 0, budget: 0 },
          latency_p50_ms: 800,
          latency_p95_ms: 1500,
          tokens: { prompt: 1000, completion: 400, cached: 0, reasoning: 0 },
          cost_unknown: 0,
          degraded: 0,
          feedback_up: 4,
          feedback_down: 0,
        },
      });
    }
    if (url.includes("/api/admin/copilot/budget")) {
      return jsonRes({
        month: "2026-12",
        limit_usd: 2.0,
        warning_usd: 1.6,
        spent_usd: 0.012,
        reserved_usd: 0,
        remaining_usd: 1.988,
        warning_active: false,
        engine_policy: { status: "accepted", allowed_engines: ["workflow", "agent"], default_engine: "agent" },
      });
    }
    if (url.includes("/api/admin/copilot/cases")) {
      return jsonRes([]);
    }
    if (
      url.includes("/api/admin/traces") ||
      url.includes("/api/admin/feedback") ||
      url.includes("/api/admin/accounts") ||
      url.includes("/api/admin/usage")
    ) {
      return jsonRes([]);
    }
    if (url.endsWith("/api/admin/law-check/documents")) {
      return jsonRes(makeOverview({ enabled: scheduleEnabled, latestStatus, acked, activeJob }));
    }
    if (url.includes("/api/admin/law-check/documents/") && url.endsWith("/provisions")) {
      return jsonRes([{ id: "d7k2", address: "Điều 7 Khoản 2", kind: "clause" }]);
    }
    if (url.includes("/api/admin/law-check/results") && method === "GET") {
      const ov = makeOverview({ enabled: scheduleEnabled, latestStatus, acked, activeJob });
      return jsonRes(ov.documents[0].latest_check ? [ov.documents[0].latest_check] : []);
    }
    if (url.endsWith("/api/admin/law-check/run") && method === "POST") {
      const b = parsedBody as { mode?: string };
      if (b?.mode === "all") {
        activeJob = {
          mode: "all",
          trigger_kind: "manual",
          total: 10,
          completed: 2,
          current_doc_id: "168/2024/NĐ-CP",
          outdated_count: 1,
          repealed_count: 0,
          up_to_date_count: 1,
          unverified_count: 0,
          error_count: 0,
          cost_usd: 0.0004,
          started_at: "2026-12-28T10:00:00Z",
          stop_requested: false,
          last_error: null,
        };
        return jsonRes({ mode: "all", result: null, active_job: activeJob });
      }
      latestStatus = "outdated";
      const ov = makeOverview({ enabled: scheduleEnabled, latestStatus, acked, activeJob });
      return jsonRes({ mode: "single", result: ov.documents[0].latest_check, active_job: null });
    }
    if (url.endsWith("/api/admin/law-check/stop") && method === "POST") {
      activeJob = null;
      return jsonRes({ stop_requested: true, active_job: null });
    }
    if (url.endsWith("/api/admin/law-check/schedule") && method === "PUT") {
      const b = parsedBody as { enabled?: boolean; interval_days?: number };
      if (typeof b?.enabled === "boolean") scheduleEnabled = b.enabled;
      return jsonRes(makeSchedule(scheduleEnabled, b?.interval_days ?? 30));
    }
    if (url.includes("/api/admin/law-check/results/") && url.endsWith("/ack") && method === "POST") {
      acked = true;
      const ov = makeOverview({ enabled: scheduleEnabled, latestStatus, acked, activeJob });
      return jsonRes(ov.documents[0].latest_check);
    }
    if (url.endsWith("/api/admin/copilot/companion/message") && method === "POST") {
      if (overrides?.onCompanion) {
        return jsonRes(overrides.onCompanion(parsedBody));
      }
      return jsonRes({
        kind: "llm_reply",
        reply: "7 ngày qua có 12 lượt hỏi, chi phí $0.01.",
        llm_used: true,
        cost_usd: 0.0001,
        privacy_blocked: false,
        ui_action: null,
        proposed_confirmations: [],
      });
    }
    return jsonRes({});
  });

  vi.stubGlobal("fetch", mock);
  return { calls };
}

beforeEach(() => {
  try {
    window.localStorage?.clear?.();
    window.sessionStorage?.clear?.();
    window.history.replaceState(null, "", "/admin.html");
  } catch {}
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Admin Law Check & AI Copilot UI", () => {
  it("opens Law Check tab, toggles 30-day schedule, and runs single document check", async () => {
    const { calls } = setupMockFetch();
    render(<AdminApp />);

    fireEvent.click(await screen.findByRole("button", { name: "Kiểm tra luật" }));
    await screen.findByRole("heading", { name: "Kiểm tra văn bản luật" });
    await screen.findByRole("heading", { name: "168/2024/NĐ-CP" });

    // Bật/tắt lịch định kỳ 30 ngày
    fireEvent.click(screen.getByRole("button", { name: /Định kỳ 30 ngày: Bật/i }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "PUT" && c.url.endsWith("/api/admin/law-check/schedule"))).toBe(true);
    });
    await screen.findByRole("button", { name: /Định kỳ 30 ngày: Tắt/i });

    // Admin tự kích hoạt kiểm tra 1 văn bản và đánh dấu đã xem
    fireEvent.click(screen.getByRole("button", { name: "Kiểm tra văn bản" }));
    await screen.findByText(/Phát hiện Nghị định 99\/2026\/NĐ-CP/i);
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/api/admin/law-check/run"))).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "Đánh dấu đã xem" }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/api/admin/law-check/results/42/ack"))).toBe(true);
    });
  });

  it("supports batch check all and stop action", async () => {
    const { calls } = setupMockFetch();
    render(<AdminApp />);

    fireEvent.click(await screen.findByRole("button", { name: "Kiểm tra luật" }));
    await screen.findByRole("heading", { name: "Kiểm tra văn bản luật" });

    fireEvent.click(screen.getByRole("button", { name: "Kiểm tra toàn bộ" }));
    await screen.findByRole("button", { name: /Dừng \(2\/10\)/i });

    fireEvent.click(screen.getByRole("button", { name: /Dừng \(2\/10\)/i }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/api/admin/law-check/stop"))).toBe(true);
    });
  });

  it("renders Admin AI Copilot confirmation card and only calls write API after click", async () => {
    const { calls } = setupMockFetch({
      onCompanion: () => ({
        kind: "proposed_confirmation",
        reply: "Tôi đã chuẩn bị lệnh kiểm tra văn bản 168/2024/NĐ-CP.",
        llm_used: true,
        cost_usd: 0.0001,
        privacy_blocked: false,
        ui_action: null,
        proposed_confirmations: [
          {
            action: "run_law_check",
            kind: "run_law_check",
            title: "Kiểm tra văn bản 168/2024/NĐ-CP",
            description: "Kiểm tra văn bản 168/2024/NĐ-CP",
            impact: "Đối chiếu nguồn chính thức.",
            method: "POST",
            endpoint: "/api/admin/law-check/run",
            body: { mode: "single", doc_id: "168/2024/NĐ-CP" },
            payload: { mode: "single", doc_id: "168/2024/NĐ-CP" },
          },
        ],
      }),
    });

    render(<AdminApp />);
    await screen.findByText("AI Copilot Quản trị");

    fireEvent.click(screen.getByRole("button", { name: "Văn bản outdated" }));
    await screen.findByText("Kiểm tra văn bản 168/2024/NĐ-CP");

    // Chưa bấm xác nhận -> tuyệt đối chưa gọi POST /api/admin/law-check/run
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/api/admin/law-check/run"))).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: "Xác nhận" }));
    await waitFor(() => {
      expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/api/admin/law-check/run"))).toBe(true);
    });
    // Sau khi xác nhận, Copilot hiển thị ngay kết quả kiểm tra trong khung chat
    await screen.findByText(/Kết quả kiểm tra 168\/2024\/NĐ-CP/i);
    expect(screen.getByText(/Phát hiện Nghị định 99\/2026\/NĐ-CP/i)).toBeTruthy();
  });

  it("persists active tab, Law Check filter/query/provision draft, and Copilot mode across F5 reload", async () => {
    setupMockFetch();
    const first = render(<AdminApp />);

    fireEvent.click(await screen.findByRole("button", { name: "Kiểm tra luật" }));
    await screen.findByRole("heading", { name: "Kiểm tra văn bản luật" });
    await screen.findByRole("heading", { name: "168/2024/NĐ-CP" });

    // Nhập từ khoá tìm kiếm, điều khoản đang gõ, và thu gọn Copilot
    const searchInput = screen.getByPlaceholderText("Tìm số hiệu hoặc tên văn bản...") as HTMLInputElement;
    fireEvent.change(searchInput, { target: { value: "168" } });
    const provInput = screen.getByPlaceholderText(/Kiểm tra riêng Điều/i) as HTMLInputElement;
    fireEvent.change(provInput, { target: { value: "Điều 7 Khoản 2" } });
    fireEvent.click(screen.getByRole("button", { name: "Thu gọn AI Agent" }));

    // Giả lập F5: unmount và render lại với hash + storage giữ nguyên
    first.unmount();
    render(<AdminApp />);

    await screen.findByRole("heading", { name: "Kiểm tra văn bản luật" });
    await screen.findByRole("heading", { name: "168/2024/NĐ-CP" });
    expect((screen.getByPlaceholderText("Tìm số hiệu hoặc tên văn bản...") as HTMLInputElement).value).toBe("168");
    expect((screen.getByPlaceholderText(/Kiểm tra riêng Điều/i) as HTMLInputElement).value).toBe("Điều 7 Khoản 2");
    expect(screen.getByRole("button", { name: "Mở AI Agent" })).toBeTruthy();
  });

  it("renders Copilot Markdown reply with heading, bold, inline code, bullet list, and GFM table", async () => {
    setupMockFetch({
      onCompanion: () => ({
        kind: "llm_reply",
        reply:
          "## Tóm tắt 7 ngày qua\n\n**Lượt hỏi**\n- Tổng **28 lượt** với intent `phap_luat`\n\n| Trạng thái | Số lượt |\n|---|---:|\n| Trả lời | 15 |\n| **Lỗi** | **6** |",
        llm_used: true,
        cost_usd: 0.0001,
        privacy_blocked: false,
        ui_action: null,
        proposed_confirmations: [],
      }),
    });

    render(<AdminApp />);
    await screen.findByText("AI Copilot Quản trị");
    fireEvent.click(screen.getByRole("button", { name: "Tóm tắt 7 ngày" }));

    const heading = await screen.findByRole("heading", { name: "Tóm tắt 7 ngày qua" });
    expect(heading.textContent).toBe("Tóm tắt 7 ngày qua");
    expect(screen.getByText("28 lượt").tagName).toBe("STRONG");
    expect(screen.getByText("phap_luat").tagName).toBe("CODE");
    expect(screen.getByRole("table")).toBeTruthy();
    expect(screen.getByText("Trạng thái").tagName).toBe("TH");
    expect(screen.getByText("15").tagName).toBe("TD");
    expect(screen.queryByText(/\|---\|/)).toBeNull();
  });

  it("persists Copilot chat history across F5 reload and allows clearing", async () => {
    setupMockFetch();
    const first = render(<AdminApp />);
    await screen.findByText("AI Copilot Quản trị");

    fireEvent.click(screen.getByRole("button", { name: "Tóm tắt 7 ngày" }));
    await screen.findByText(/7 ngày qua có 12 lượt hỏi/i);

    // Giả lập F5: unmount và mount lại
    first.unmount();
    render(<AdminApp />);
    expect(await screen.findByText(/7 ngày qua có 12 lượt hỏi/i)).toBeTruthy();

    // Admin có thể chủ động xoá hội thoại khi muốn
    fireEvent.click(screen.getByRole("button", { name: "Xoá hội thoại AI Agent" }));
    expect(screen.queryByText(/7 ngày qua có 12 lượt hỏi/i)).toBeNull();
  });
});
