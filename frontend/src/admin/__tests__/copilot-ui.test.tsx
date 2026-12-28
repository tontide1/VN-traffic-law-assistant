// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AdminApp } from "../AdminApp";

interface Sent {
  method: string;
  url: string;
  headers: Headers;
  body: BodyInit | null | undefined;
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const sse = (frames: string) =>
  new Response(frames, { status: 200, headers: { "Content-Type": "text/event-stream" } });
const empty = (status = 204) => new Response(null, { status });

const ADMIN = { email: "admin@example.com", is_admin: true, role: "admin" as const };
const STATS = {
  days: [],
  totals: {
    turns: 0, cost_usd: 0, guests: 0, accounts: 0,
    by_status: { answer: 0, answer_warning: 0, refusal: 0, xa_giao: 0, error: 0, budget: 0 },
    latency_p50_ms: null, latency_p95_ms: null,
    tokens: { prompt: 0, completion: 0, cached: 0, reasoning: 0 },
    cost_unknown: 0, degraded: 0, feedback_up: 0, feedback_down: 0,
  },
};

const BASE_CASE = {
  id: 11,
  source_kind: "feedback" as const,
  schedule_key: null,
  feedback_kind: "citation" as const,
  feedback_id: 3,
  target_doc_id: "168/2024/NĐ-CP",
  target_scope_level: "article" as const,
  target_provision_ref: "Điều 7",
  check_as_of_date: "2026-12-20",
  status: "ready_for_review",
  due_at: null,
  closed_at: null,
  closed_by_account_id: null,
  created_at: "2026-12-20T01:00:00Z",
};

const BASE_FEEDBACK = {
  kind: "citation" as const,
  id: 3,
  trace_id: 9,
  trace_status: "answer",
  intent: "traffic",
  address: "168/2024/NĐ-CP",
  note: "Sai số hiệu nghị định?",
  rating: null,
  chunk_id: null,
  reason: "het_hieu_luc",
  created_at: "2026-12-20T01:00:00Z",
};

const EVIDENCE = {
  id: 1,
  case_id: 11,
  run_id: null,
  source_origin: "admin_manual",
  evidence_kind: "effectivity_history",
  facts: [
    {
      target_doc_id: "168/2024/NĐ-CP",
      target_scope_level: "article",
      target_provision_ref: "Điều 7",
      locator: "Trang 1",
      effect: "unchanged",
      effective_on: null,
      history_through: "2026-12-20",
      origin: "admin",
      confirmed_by_account_id: 1,
      confirmed_at: "2026-12-20T01:30:00Z",
    },
  ],
  url: "https://vbpl.vn/tw/Pages/vbpq-lichsu.aspx",
  final_url: "https://vbpl.vn/tw/Pages/vbpq-lichsu.aspx",
  accessed_at: "2026-12-20T01:30:00Z",
  http_status: 200,
  content_type: "text/html",
  sha256: "abcdef0123456789",
  byte_length: 120,
  storage_relpath: null,
  excerpt_text: "Tình trạng hiệu lực: Còn hiệu lực",
  pinned_for_approval: false,
};

const DRAFT = {
  verdict: "verified_no_change",
  check_as_of_date: "2026-12-20",
  summary: "Bản gốc Agent",
  proposed_action: "Giữ nguyên kết luận",
  claims: [{ statement: "Văn bản còn hiệu lực", evidence_ids: [1], locator: "Trang 1" }],
  missing_items: ["Lịch sử hiệu lực đầy đủ"],
  policy_violations: [],
};

const makeRun = (over: Record<string, unknown> = {}) => ({
  id: 7,
  case_id: 11,
  engine_mode: "workflow" as const,
  status: "running",
  step_count: 1,
  tool_call_count: 0,
  cost_usd: 0.01,
  cost_unknown: false,
  last_call_uncertain: false,
  cancel_requested_at: null,
  state: {},
  draft: null,
  ...over,
});

const makeBudget = (over: Record<string, unknown> = {}) => ({
  month: "2026-12",
  limit: 2,
  warning: 1.6,
  spent: 0.1,
  reserved: 0,
  remaining: 1.9,
  warning_active: false,
  engine_policy: { status: "accepted", allowed_engines: ["workflow"], default_engine: "workflow" },
  ...over,
});

const makeDetail = (over: {
  case?: Record<string, unknown>;
  feedback?: Record<string, unknown> | null;
  evidences?: unknown[];
  excerpts?: unknown[];
  approvals?: unknown[];
  feedback_resolution?: unknown;
  latest_run?: Record<string, unknown> | null;
} = {}) => ({
  case: { ...BASE_CASE, ...(over.case ?? {}) },
  feedback: over.feedback === undefined ? BASE_FEEDBACK : over.feedback,
  evidences: over.evidences ?? [EVIDENCE],
  excerpts: over.excerpts ?? [],
  approvals: over.approvals ?? [],
  feedback_resolution: over.feedback_resolution ?? null,
  latest_run: over.latest_run === undefined ? null : over.latest_run,
});

type Handler = (req: Sent) => Response | Promise<Response> | null;

function stubApi(options: {
  budget?: Record<string, unknown>;
  cases?: unknown[];
  detail?: Record<string, unknown>;
  handler?: Handler;
} = {}) {
  const sent: Sent[] = [];
  const budget = options.budget ?? makeBudget();
  const cases = options.cases ?? [BASE_CASE];
  const detail = options.detail ?? makeDetail();
  const fetchMock = async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = String(input);
    const method = init.method ?? "GET";
    const req: Sent = { method, url, headers: new Headers(init.headers ?? undefined), body: init.body };
    sent.push(req);
    const custom = await options.handler?.(req);
    if (custom) return custom;
    if (url === "/api/admin/session" && method === "GET") return json(ADMIN);
    if (url === "/api/admin/accounts" && method === "GET") return json([]);
    if (url === "/api/admin/usage" && method === "GET") return json([]);
    if (url.startsWith("/api/admin/stats/daily") && method === "GET") return json(STATS);
    if (url === "/api/admin/copilot/budget" && method === "GET") return json(budget);
    if (url === "/api/admin/copilot/cases" && method === "GET") return json(cases);
    if (/^\/api\/admin\/copilot\/cases\/\d+$/.test(url) && method === "GET") return json(detail);
    if (method === "POST" || method === "DELETE") return empty(204);
    throw new Error(`Unexpected request ${method} ${url}`);
  };
  vi.stubGlobal("fetch", fetchMock);
  return { sent, fetchMock, budget, detail };
}

const openCases = async () => {
  fireEvent.click(await screen.findByRole("button", { name: "Hồ sơ" }));
  await screen.findByRole("heading", { name: "Hồ sơ rà soát" });
  await screen.findByRole("tab", { name: "Tổng quan" });
};

const openEvidenceForm = () => {
  fireEvent.click(screen.getByRole("tab", { name: /Bằng chứng/ }));
  const addButtons = screen.getAllByRole("button", { name: /Thêm nguồn/ });
  fireEvent.click(addButtons[0]);
};

const openApproveTab = () => {
  fireEvent.click(screen.getByRole("tab", { name: /Phê duyệt/ }));
};

const caseRunPanel = () => screen.getByRole("region", { name: "Tiến trình điều tra" });

const bodyJson = (req: Sent | undefined) => JSON.parse(String(req?.body ?? "{}")) as Record<string, unknown>;

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Web Admin Copilot UI — ngân sách và chính sách chạy", () => {
  it("cảnh báo chip từ $1.60 và chặn khởi chạy ở $2.00 nhưng vẫn mở form thủ công", async () => {
    const warn = stubApi({
      budget: makeBudget({ spent: 1.65, remaining: 0.35, warning_active: true }),
    });
    render(<AdminApp />);
    const chip1 = await screen.findByLabelText(/Ngân sách Copilot/);
    await waitFor(() => expect(chip1.getAttribute("data-warning")).toBe("true"));
    await openCases();
    expect((screen.getByRole("button", { name: "Điều tra" }) as HTMLButtonElement).disabled).toBe(false);
    expect(warn.sent.some((r) => r.url.includes("/runs"))).toBe(false);

    cleanup();
    vi.unstubAllGlobals();
    const blocked = stubApi({
      budget: makeBudget({ spent: 2, reserved: 0, remaining: 0, warning_active: true }),
    });
    render(<AdminApp />);
    const chip2 = await screen.findByLabelText(/Ngân sách Copilot/);
    await waitFor(() => expect(chip2.getAttribute("data-warning")).toBe("true"));
    expect(chip2.getAttribute("data-blocked")).toBe("true");
    await openCases();
    const start = screen.getByRole("button", { name: "Điều tra" }) as HTMLButtonElement;
    expect(start.disabled).toBe(true);
    expect(screen.getAllByText(/Đã chạm trần ngân sách Copilot/).length).toBeGreaterThan(0);
    openEvidenceForm();
    expect((screen.getByLabelText("URL nguồn chính thức") as HTMLInputElement).disabled).toBe(false);
    openApproveTab();
    const approve = screen.getByRole("button", { name: "Duyệt phiếu" }) as HTMLButtonElement;
    expect(approve.disabled).toBe(false);
    expect(blocked.sent.some((r) => r.method === "POST")).toBe(false);
  });

  it("không chạy điều tra trên hồ sơ đã đóng", async () => {
    stubApi({ detail: makeDetail({ case: { status: "closed", closed_at: BASE_CASE.created_at } }) });
    render(<AdminApp />);
    await openCases();
    await screen.findByText("Hồ sơ đã đóng.");
    expect((screen.getByRole("button", { name: "Điều tra" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("engine_policy chưa đạt (pending/manual_only) khóa chạy và tiếp tục kèm lý do", async () => {
    const pending = stubApi({
      budget: makeBudget({
        engine_policy: { status: "pending", allowed_engines: [], default_engine: null },
      }),
      detail: makeDetail({
        latest_run: makeRun({ id: 8, status: "paused_restart", cost_usd: 0.04 }),
      }),
    });
    render(<AdminApp />);
    await openCases();
    const start = screen.getByRole("button", { name: "Điều tra lại" }) as HTMLButtonElement;
    expect(start.disabled).toBe(true);
    expect(screen.getAllByText(/pending/).length).toBeGreaterThan(0);
    const resume = within(caseRunPanel()).getByRole("button", { name: "Tiếp tục" }) as HTMLButtonElement;
    expect(resume.disabled).toBe(true);
    expect(pending.sent.some((r) => r.url.includes("/runs"))).toBe(false);
    openEvidenceForm();
    fireEvent.change(screen.getByLabelText("URL nguồn chính thức"), { target: { value: "https://vbpl.vn/x" } });
    expect((screen.getByLabelText("URL nguồn chính thức") as HTMLInputElement).value).toBe("https://vbpl.vn/x");
  });

  it("accepted chỉ cho chọn nhánh đạt, chọn sẵn mặc định và không gửi engine_mode khi tiếp tục", async () => {
    const accepted = stubApi({
      budget: makeBudget({
        engine_policy: { status: "accepted", allowed_engines: ["workflow", "agent"], default_engine: "agent" },
      }),
      handler: (req) => {
        if (req.url === "/api/admin/copilot/cases/11/runs" && req.method === "POST") {
          return json(makeRun({ id: 12, engine_mode: "agent" }), 201);
        }
        if (req.url === "/api/admin/copilot/runs/12/stream") {
          return sse(`id: 1\nevent: done\ndata: ${JSON.stringify({ status: "draft_ready", cost_usd: 0.03 })}\n\n`);
        }
        return null;
      },
    });
    render(<AdminApp />);
    await openCases();
    const select = screen.getByLabelText("Nhánh điều tra") as HTMLSelectElement;
    expect(select.value).toBe("agent");
    expect(Array.from(select.options).map((o) => o.value)).toEqual(["workflow", "agent"]);
    fireEvent.click(screen.getByRole("button", { name: "Điều tra" }));
    await waitFor(() => expect(accepted.sent.some((r) => r.url === "/api/admin/copilot/cases/11/runs")).toBe(true));
    const runReq = accepted.sent.find((r) => r.url === "/api/admin/copilot/cases/11/runs");
    expect(bodyJson(runReq)).toEqual({ engine_mode: "agent" });
    expect(runReq?.headers.get("X-Requested-With")).toBe("XMLHttpRequest");

    cleanup();
    vi.unstubAllGlobals();
    const resume = stubApi({
      budget: makeBudget({
        engine_policy: { status: "accepted", allowed_engines: ["workflow"], default_engine: "workflow" },
      }),
      detail: makeDetail({
        latest_run: makeRun({ id: 9, status: "paused_restart", engine_mode: "agent", cost_usd: 0.05 }),
      }),
    });
    render(<AdminApp />);
    await openCases();
    const resumeBtn = within(caseRunPanel()).getByRole("button", { name: "Tiếp tục" }) as HTMLButtonElement;
    expect(resumeBtn.disabled).toBe(true);
    expect(screen.getByText(/không được phép theo chính sách/)).toBeTruthy();
    expect(resume.sent.some((r) => r.url.includes("/resume"))).toBe(false);
  });

  it("nhánh bị loại không chọn được; paused_restart từ latest_run chờ Admin bấm Tiếp tục", async () => {
    const onlyWorkflow = stubApi();
    render(<AdminApp />);
    await openCases();
    expect(screen.queryByLabelText("Nhánh điều tra")).toBeNull();
    expect(screen.getByLabelText("Nhánh được phép").textContent).toContain("workflow");
    expect(screen.queryByText(/agent/)).toBeNull();
    expect(onlyWorkflow.sent.some((r) => r.method === "POST")).toBe(false);

    cleanup();
    vi.unstubAllGlobals();
    let resumed = false;
    const paused = stubApi({
      detail: makeDetail({
        latest_run: makeRun({
          id: 8,
          status: "paused_restart",
          engine_mode: "workflow",
          cost_usd: 0.04,
          last_call_uncertain: true,
        }),
      }),
      handler: (req) => {
        if (req.url === "/api/admin/copilot/runs/8/resume" && req.method === "POST") {
          resumed = true;
          return json(makeRun({ id: 8, status: "running", cost_usd: 0.04, last_call_uncertain: true }));
        }
        if (req.url === "/api/admin/copilot/runs/8/stream") {
          return sse(
            `event: snapshot\ndata: ${JSON.stringify({
              run: makeRun({ id: 8, status: "draft_ready", cost_usd: 0.06, draft: DRAFT }),
              last_event_id: 4,
            })}\n\n`,
          );
        }
        if (urlIsDetail(req)) {
          return json(makeDetail({
            latest_run: makeRun({
              id: 8,
              status: resumed ? "draft_ready" : "paused_restart",
              cost_usd: resumed ? 0.06 : 0.04,
              last_call_uncertain: true,
              draft: resumed ? DRAFT : null,
            }),
          }));
        }
        return null;
      },
    });
    render(<AdminApp />);
    await openCases();
    expect(screen.getByText(/Backend hoặc PC đã khởi động lại/)).toBeTruthy();
    expect(paused.sent.some((r) => r.url.includes("/stream"))).toBe(false);
    fireEvent.click(within(caseRunPanel()).getByRole("button", { name: "Tiếp tục" }));
    await waitFor(() => expect(paused.sent.some((r) => r.url === "/api/admin/copilot/runs/8/resume")).toBe(true));
    const resumeReq = paused.sent.find((r) => r.url === "/api/admin/copilot/runs/8/resume");
    expect(bodyJson(resumeReq)).toEqual({});
    expect(resumeReq?.headers.get("X-Requested-With")).toBe("XMLHttpRequest");
    await waitFor(() => expect(paused.sent.some((r) => r.url === "/api/admin/copilot/runs/8/stream")).toBe(true));
  });
});

describe("Web Admin Copilot UI — nghiệp vụ thủ công & lỗi 422", () => {
  it("422 khi duyệt hiện nguyên văn detail qua call<T> thật, giữ dữ liệu đang sửa và không tự đóng", async () => {
    const detail = makeDetail({
      latest_run: makeRun({ id: 7, status: "draft_ready", cost_usd: 0.02, draft: DRAFT }),
    });
    const api = stubApi({
      detail,
      handler: (req) => {
        if (req.url === "/api/admin/copilot/cases/11/approve" && req.method === "POST") {
          return json({
            detail: "Thiếu lịch sử hiệu lực đến ngày kiểm tra. Vui lòng bổ sung nguồn.",
            policy_violations: ["missing_effectivity_history"],
          }, 422);
        }
        return null;
      },
    });
    render(<AdminApp />);
    await openCases();
    openApproveTab();
    const summary = screen.getByLabelText("Tóm tắt kết luận") as HTMLTextAreaElement;
    expect(summary.value).toBe("Bản gốc Agent");
    fireEvent.change(summary, { target: { value: "Bản sửa của Admin" } });
    fireEvent.click(screen.getByText(/Nâng cao/));
    const diff = screen.getByLabelText("So sánh bản gốc Agent và bản sửa");
    expect(diff.textContent).toContain("Bản gốc Agent");
    expect(diff.textContent).toContain("Bản sửa của Admin");
    fireEvent.click(screen.getByRole("button", { name: "Duyệt phiếu" }));

    const alert = await screen.findByText("Thiếu lịch sử hiệu lực đến ngày kiểm tra. Vui lòng bổ sung nguồn.");
    expect(alert.getAttribute("role")).toBe("alert");
    expect((screen.getByLabelText("Tóm tắt kết luận") as HTMLTextAreaElement).value).toBe("Bản sửa của Admin");
    expect(screen.getByLabelText("So sánh bản gốc Agent và bản sửa").textContent).toContain("Bản sửa của Admin");
    const approve = api.sent.find((r) => r.url === "/api/admin/copilot/cases/11/approve");
    expect(approve?.method).toBe("POST");
    expect(approve?.headers.get("X-Requested-With")).toBe("XMLHttpRequest");
    const approveBody = bodyJson(approve);
    expect((approveBody.decision as Record<string, unknown>).summary).toBe("Bản sửa của Admin");
    expect(approveBody.approval_mode).toBe("ai_assisted");
    expect(approveBody.run_id).toBe(7);
    expect((approveBody.agent_draft_snapshot as Record<string, unknown>).summary).toBe("Bản gốc Agent");
    const sentClaims = (approveBody.decision as { claims: Record<string, unknown>[] }).claims;
    expect(sentClaims[0].statement).toBe("Văn bản còn hiệu lực");
    expect(api.sent.some((r) => r.url.endsWith("/close"))).toBe(false);
  });

  it("khôi phục bản nháp đã hoàn tất từ latest_run sau reload, không tự mở stream hay tự ghi", async () => {
    const api = stubApi({
      detail: makeDetail({
        latest_run: makeRun({ id: 7, status: "draft_ready", cost_usd: 0.02, draft: DRAFT, state: undefined }),
      }),
    });
    render(<AdminApp />);
    await openCases();
    expect(screen.getAllByText("Bản gốc Agent").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Văn bản còn hiệu lực/).length).toBeGreaterThan(0);
    openApproveTab();
    const summary = screen.getByLabelText("Tóm tắt kết luận") as HTMLTextAreaElement;
    expect(summary.value).toBe("Bản gốc Agent");
    expect((screen.getByLabelText(/Kết luận/) as HTMLSelectElement).value).toBe("verified_no_change");
    expect(api.sent.some((r) => r.method === "POST")).toBe(false);
    expect(api.sent.some((r) => r.url.includes("/stream"))).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Duyệt phiếu" }));
    await waitFor(() => expect(api.sent.some((r) => r.url === "/api/admin/copilot/cases/11/approve")).toBe(true));
    expect(api.sent.some((r) => r.url.includes("/stream"))).toBe(false);
    expect(api.sent.some((r) => r.url.includes("/runs"))).toBe(false);
    const approve = api.sent.find((r) => r.url === "/api/admin/copilot/cases/11/approve");
    expect(bodyJson(approve).run_id).toBe(7);
  });

  it("form nguồn gửi nhiều dữ kiện trên một nguồn qua JSON call<T>", async () => {
    const api = stubApi({
      handler: (req) => {
        if (req.url === "/api/admin/copilot/cases/11/evidence" && req.method === "POST") {
          return json({ ...EVIDENCE, id: 2 });
        }
        return null;
      },
    });
    render(<AdminApp />);
    await openCases();
    openEvidenceForm();
    fireEvent.change(screen.getByLabelText("URL nguồn chính thức"), { target: { value: "https://vbpl.vn/a" } });
    fireEvent.change(screen.getByLabelText("Trích đoạn đối chiếu"), { target: { value: "Toàn văn điều 7" } });
    fireEvent.click(screen.getByRole("button", { name: /Thêm điều khoản \/ dữ kiện/ }));
    const docs = screen.getAllByLabelText("Văn bản chịu tác động (doc_id / số hiệu)") as HTMLInputElement[];
    fireEvent.change(docs[0], { target: { value: "168/2024/NĐ-CP" } });
    fireEvent.change(docs[1], { target: { value: "236/2026/NĐ-CP" } });
    const provisions = screen.getAllByLabelText("Điều / khoản / điểm / phụ lục") as HTMLInputElement[];
    fireEvent.change(provisions[0], { target: { value: "Điều 7 Khoản 2" } });
    fireEvent.change(provisions[1], { target: { value: "Điều 8" } });
    const effects = screen.getAllByLabelText("Tác động") as HTMLSelectElement[];
    fireEvent.change(effects[0], { target: { value: "amended" } });
    fireEvent.change(effects[1], { target: { value: "repealed" } });
    const effectiveDates = screen.getAllByLabelText("Ngày có hiệu lực") as HTMLInputElement[];
    fireEvent.change(effectiveDates[0], { target: { value: "2026-01-01" } });
    fireEvent.change(effectiveDates[1], { target: { value: "2026-01-01" } });
    const locators = screen.getAllByLabelText("Vị trí trong nguồn (locator)") as HTMLInputElement[];
    fireEvent.change(locators[0], { target: { value: "Trang 2" } });
    fireEvent.change(locators[1], { target: { value: "Trang 5" } });
    fireEvent.click(screen.getByRole("button", { name: "Lưu nguồn thủ công" }));
    await waitFor(() => expect(api.sent.filter((r) => r.url === "/api/admin/copilot/cases/11/evidence").length).toBe(1));
    const first = api.sent.find((r) => r.url === "/api/admin/copilot/cases/11/evidence");
    expect(first?.body).not.toBeInstanceOf(FormData);
    expect(first?.headers.get("X-Requested-With")).toBe("XMLHttpRequest");
    const payload = bodyJson(first);
    expect(payload.evidence_kind).toBe("effectivity_history");
    expect(payload.url).toBe("https://vbpl.vn/a");
    const facts = payload.facts as Record<string, unknown>[];
    expect(facts).toHaveLength(2);
    expect(facts[0].target_doc_id).toBe("168/2024/NĐ-CP");
    expect(facts[0].target_provision_ref).toBe("Điều 7 Khoản 2");
    expect(facts[0].effect).toBe("amended");
    expect(facts[0].effective_on).toBe("2026-01-01");
    expect(facts[0].locator).toBe("Trang 2");
    expect(facts[1].target_doc_id).toBe("236/2026/NĐ-CP");
    expect(facts[1].locator).toBe("Trang 5");
    await screen.findByText(/Đã lưu nguồn thủ công/);
  });

  it("tương thích CaseDetailOut thật: feedback lồng, resolution và approval decision dạng object", async () => {
    const detail = {
      case: {
        id: 11,
        source_kind: "feedback",
        schedule_key: null,
        feedback_kind: "citation",
        feedback_id: 3,
        target_doc_id: "168/2024/NĐ-CP",
        target_scope_level: "article",
        target_provision_ref: "Điều 7",
        check_as_of_date: "2026-12-20",
        status: "approved",
        due_at: null,
        closed_at: null,
        closed_by_account_id: null,
        created_at: "2026-12-20T01:00:00Z",
      },
      feedback: {
        kind: "citation",
        id: 3,
        trace_id: 9,
        trace_status: "answer",
        intent: "traffic",
        address: "168/2024/NĐ-CP",
        note: "Ghi chú phản hồi từ người dùng",
        rating: null,
        chunk_id: null,
        reason: "het_hieu_luc",
        created_at: "2026-12-20T01:00:00Z",
      },
      evidences: [EVIDENCE],
      excerpts: [],
      approvals: [{
        id: 5,
        case_id: 11,
        run_id: null,
        approval_mode: "manual",
        supersedes_approval_id: null,
        approved_by_account_id: 1,
        decision: {
          verdict: "verified_no_change",
          check_as_of_date: "2026-12-20",
          summary: "Đã duyệt xong",
          proposed_action: "Giữ nguyên",
          claims: [{ statement: "Nhận định A", evidence_ids: [1], locator: "Trang 1" }],
          missing_items: [],
          policy_violations: [],
        },
        conflict_resolutions: [],
        evidence_ids: [1],
        approved_at: "2026-12-20T02:00:00Z",
      }],
      feedback_resolution: {
        feedback_kind: "citation",
        feedback_id: 3,
        resolved_by_account_id: 1,
        resolved_at: "2026-12-20T03:00:00Z",
        resolution_note: "Đã trả lời",
        linked_case_id: 11,
      },
      latest_run: null,
    };
    stubApi({ detail });
    render(<AdminApp />);
    await openCases();
    expect(screen.getByRole("heading", { name: "Ghi chú phản hồi từ người dùng" })).toBeTruthy();
    expect(screen.getAllByText(/168\/2024\/NĐ-CP/).length).toBeGreaterThan(0);
    expect(screen.getByText(/· đã đóng/)).toBeTruthy();
    expect(screen.getAllByText("Đã duyệt xong").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Nhận định A/).length).toBeGreaterThan(0);
  });

  it("tệp nguồn gửi đúng một request JSON filename/content_base64 qua call<T>, không multipart", async () => {
    const api = stubApi({
      handler: (req) => {
        if (req.url === "/api/admin/copilot/cases/11/evidence" && req.method === "POST") {
          if (req.body instanceof FormData) throw new Error("Không được gửi multipart");
          return json({ ...EVIDENCE, id: 3 });
        }
        return null;
      },
    });
    render(<AdminApp />);
    await openCases();
    openEvidenceForm();
    fireEvent.change(screen.getByLabelText("URL nguồn chính thức"), { target: { value: "https://vbpl.vn/c" } });
    const fileInput = screen.getByLabelText(/Tệp nguồn/) as HTMLInputElement;
    fireEvent.change(fileInput, { target: { files: [new File(["noi dung tep"], "nguon.pdf", { type: "application/pdf" })] } });
    fireEvent.click(screen.getByRole("button", { name: "Lưu nguồn thủ công" }));
    await screen.findByText(/Đã lưu nguồn thủ công/);
    const requests = api.sent.filter((r) => r.url === "/api/admin/copilot/cases/11/evidence");
    expect(requests).toHaveLength(1);
    const request = requests[0];
    expect(request.body).not.toBeInstanceOf(FormData);
    expect(request.headers.get("Content-Type")).toBe("application/json");
    expect(request.headers.get("X-Requested-With")).toBe("XMLHttpRequest");
    const payload = bodyJson(request);
    expect(payload.filename).toBe("nguon.pdf");
    expect(payload.content_base64).toBe(btoa("noi dung tep"));
    expect(payload.facts).toEqual([]);
  });
});

describe("Web Admin Copilot UI — Companion 3 chế độ & SSE", () => {
  it("3 chế độ Companion, đồng bộ ui_action và chỉ gọi API ghi sau khi bấm xác nhận", async () => {
    const confirmation = {
      action: "close_case",
      kind: "close_case",
      title: "Đóng hồ sơ #11",
      description: "Đóng hồ sơ #11",
      impact: "Bắt đầu đồng hồ lưu trữ tạm 90 ngày, không đóng phản hồi.",
      method: "POST",
      endpoint: "/api/admin/copilot/cases/11/close",
      body: {},
      payload: {},
      case_id: 11,
      feedback_kind: null,
      feedback_id: null,
      account_id: null,
      missing_context: [],
    };
    const api = stubApi({
      handler: (req) => {
        if (req.url === "/api/admin/copilot/companion/message" && req.method === "POST") {
          return json({
            kind: "proposed_confirmation",
            reply: "Đã mở hồ sơ #11. Cần bạn bấm xác nhận để đóng hồ sơ.",
            llm_used: false,
            cost_usd: 0,
            privacy_blocked: false,
            ui_action: {
              type: "open_case",
              action: "open_case",
              tab: "cases",
              case_id: 11,
              run_id: null,
              feedback_kind: null,
              feedback_id: null,
              filter: null,
            },
            proposed_confirmation: {
              requires_admin_confirmation: true,
              actions: [confirmation],
              action: "close_case",
              kind: "close_case",
              description: "Đóng hồ sơ #11",
              impact: "Bắt đầu đồng hồ lưu trữ tạm 90 ngày, không đóng phản hồi.",
              method: "POST",
              endpoint: "/api/admin/copilot/cases/11/close",
              case_id: 11,
              feedback_kind: null,
              feedback_id: null,
              account_id: null,
              payload: {},
            },
            proposed_confirmations: [confirmation],
            run: null,
            budget: null,
          });
        }
        if (req.url === "/api/admin/copilot/cases/11/close" && req.method === "POST") {
          return json({ ...BASE_CASE, status: "closed", closed_at: "2026-12-20T04:00:00Z" });
        }
        return null;
      },
    });
    render(<AdminApp />);
    await screen.findByLabelText("AI Agent Quản trị");
    expect(api.sent.some((r) => r.url.includes("/companion/message"))).toBe(false);
    expect(api.sent.some((r) => r.method === "POST")).toBe(false);
    await waitFor(() => expect(api.sent.some((r) => r.url === "/api/admin/copilot/cases/11")).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: "Hồ sơ" }));
    await screen.findByRole("heading", { name: "Hồ sơ rà soát" });
    await screen.findByRole("tab", { name: "Tổng quan" });

    fireEvent.click(screen.getByRole("button", { name: "Chuyển thành bóng bóng nổi" }));
    expect(screen.getByLabelText("Cửa sổ AI Agent nổi")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Thu gọn Agent" }));
    expect(screen.getByRole("button", { name: "Mở AI Agent" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Mở AI Agent" }));
    expect(screen.getByLabelText("Cửa sổ AI Agent nổi")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Ghim cạnh phải" }));
    expect(screen.getByLabelText("AI Agent Quản trị")).toBeTruthy();
    expect(api.sent.some((r) => r.method === "POST")).toBe(false);

    fireEvent.change(screen.getByLabelText("Yêu cầu cho AI Agent"), { target: { value: "Mở hồ sơ #11" } });
    fireEvent.click(screen.getByRole("button", { name: "Gửi yêu cầu" }));
    await screen.findByText(/Đã mở hồ sơ #11/);
    const companion = api.sent.find((r) => r.url === "/api/admin/copilot/companion/message");
    expect(companion?.headers.get("X-Requested-With")).toBe("XMLHttpRequest");
    const companionBody = bodyJson(companion);
    expect(companionBody.message).toBe("Mở hồ sơ #11");
    expect(companionBody.ui_mode).toBe("docked");
    expect(companionBody.context).toMatchObject({
      active_tab: "cases",
      case_id: 11,
      trace_id: 9,
      feedback_ref: { kind: "citation", id: 3 },
      doc_id: "168/2024/NĐ-CP",
      reason: "het_hieu_luc",
    });
    await screen.findByRole("heading", { name: "Hồ sơ rà soát" });
    await screen.findByRole("heading", { name: "Sai số hiệu nghị định?" });
    expect(screen.getByRole("button", { name: "Hồ sơ" }).getAttribute("aria-current")).toBe("page");

    const card = screen.getByRole("group", { name: "Thẻ xác nhận thao tác" });
    expect(within(card).getByText("Đóng hồ sơ #11")).toBeTruthy();
    expect(within(card).getByText(/chưa gọi API ghi/i)).toBeTruthy();
    expect(api.sent.some((r) => r.url === "/api/admin/copilot/cases/11/close")).toBe(false);
    fireEvent.click(within(card).getByRole("button", { name: /Xác nhận/ }));
    await waitFor(() => expect(api.sent.some((r) => r.url === "/api/admin/copilot/cases/11/close")).toBe(true));
    const closeReq = api.sent.find((r) => r.url === "/api/admin/copilot/cases/11/close");
    expect(closeReq?.headers.get("X-Requested-With")).toBe("XMLHttpRequest");
    await within(card).findByText(/Đã xác nhận/);
  });

  it("run đang chạy hiển thị bước/công cụ/kết quả/chi phí; reconnect gửi Last-Event-ID", async () => {
    let status = "running";
    const streamHeaders: Headers[] = [];
    const api = stubApi({
      detail: makeDetail({
        latest_run: makeRun({ id: 7, status: "running", engine_mode: "workflow", cost_usd: 0.01 }),
      }),
      handler: (req) => {
        if (req.url === "/api/admin/copilot/runs/7/stream") {
          streamHeaders.push(req.headers);
          if (streamHeaders.length === 1) {
            return sse(
              `id: 9\nevent: step_completed\ndata: ${JSON.stringify({
                step_seq: 2,
                node_name: "fetch_official_candidates",
                status: "completed",
                cost_usd: 0.05,
                summary: { fetched_count: 2 },
              })}\n\n` +
              `id: 10\nevent: tool_called\ndata: ${JSON.stringify({
                tool_name: "fetch_official_doc",
                tool_call_id: "call-1",
                ok: true,
                error_code: null,
                tool_calls_total: 1,
              })}\n\n`,
            );
          }
          status = "draft_ready";
          return sse(`id: 11\nevent: done\ndata: ${JSON.stringify({
            status: "draft_ready", step_count: 2, tool_call_count: 1, cost_usd: 0.08, cost_unknown: false,
          })}\n\n`);
        }
        if (urlIsDetail(req)) {
          return json(makeDetail({
            latest_run: makeRun({ id: 7, status, engine_mode: "workflow", cost_usd: 0.08 }),
          }));
        }
        return null;
      },
    });
    render(<AdminApp />);
    await openCases();
    await screen.findByText("Run #7");
    const panel = caseRunPanel();
    await waitFor(() => expect(within(panel).getAllByText(/fetch_official_candidates/).length).toBeGreaterThan(0));
    expect(within(panel).getAllByText(/fetch_official_doc/).length).toBeGreaterThan(0);
    expect(within(panel).getAllByText(/fetched_count/).length).toBeGreaterThan(0);
    expect(within(panel).getAllByText(/\$0\.05/).length).toBeGreaterThan(0);

    await waitFor(() => expect(streamHeaders.length).toBe(2), { timeout: 2000 });
    expect(streamHeaders[0].get("Last-Event-ID")).toBeNull();
    expect(streamHeaders[1].get("Last-Event-ID")).toBe("10");
    await waitFor(() => expect(within(panel).getByText("done")).toBeTruthy());
    expect(api.sent.some((r) => r.url === "/api/admin/copilot/runs/7/stop")).toBe(false);
  });

  it("bấm Dừng gửi POST stop kèm CSRF, nhận RunOut và giữ tiến trình đã hiển thị", async () => {
    const encoder = new TextEncoder();
    let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
    const api = stubApi({
      detail: makeDetail({
        latest_run: makeRun({ id: 7, status: "running", engine_mode: "workflow", cost_usd: 0.01 }),
      }),
      handler: (req) => {
        if (req.url === "/api/admin/copilot/runs/7/stream") {
          const body = new ReadableStream<Uint8Array>({
            start(c) {
              controller = c;
              c.enqueue(encoder.encode(
                `id: 1\nevent: step_started\ndata: ${JSON.stringify({
                  step_seq: 1, node: "agent_decide", max_steps: 8,
                })}\n\n`,
              ));
            },
          });
          return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
        }
        if (req.url === "/api/admin/copilot/runs/7/stop" && req.method === "POST") {
          controller?.enqueue(encoder.encode(`id: 2\nevent: done\ndata: ${JSON.stringify({
            status: "stopped", cost_usd: 0.02, cost_unknown: false,
          })}\n\n`));
          controller?.close();
          return json(makeRun({
            id: 7, status: "stopped", engine_mode: "workflow", cost_usd: 0.02,
            cancel_requested_at: "2026-12-20T04:00:00Z",
          }));
        }
        return null;
      },
    });
    render(<AdminApp />);
    await openCases();
    const panel = caseRunPanel();
    await waitFor(() => expect(within(panel).getAllByText(/agent_decide/).length).toBeGreaterThan(0));
    fireEvent.click(within(panel).getByRole("button", { name: "Dừng" }));
    await waitFor(() => expect(api.sent.some((r) => r.url === "/api/admin/copilot/runs/7/stop")).toBe(true));
    const stop = api.sent.find((r) => r.url === "/api/admin/copilot/runs/7/stop");
    expect(stop?.headers.get("X-Requested-With")).toBe("XMLHttpRequest");
    expect(bodyJson(stop)).toEqual({});
    expect(within(panel).getAllByText(/agent_decide/).length).toBeGreaterThan(0);
  });

  it("đồng bộ bộ lọc, ngữ cảnh đang mở và chuyển thẻ duyệt về biểu mẫu", async () => {
    const trace = { id: 18, status: "error", cost_usd: 0, latency_ms: 1, created_at: BASE_CASE.created_at, detail: {} };
    const actions = [
      { type: "filter_traces", tab: "traces", filter: { abnormal_only: true } },
      { type: "open_feedback", tab: "feedback", filter: { open_only: true }, feedback_kind: "citation", feedback_id: 3 },
    ];
    const api = stubApi({ handler: ({ url }) => {
      if (url.endsWith("/companion/message")) {
        const action = actions.shift();
        return json({ reply: "Đã xử lý", ui_action: action,
          proposed_confirmations: action ? [] : [{ action: "approve_case", case_id: 11, title: "Duyệt" }] });
      }
      if (url.startsWith("/api/admin/traces?")) return json([{ ...trace, cau_hoi: "Trace lỗi" }]);
      if (url.endsWith("/traces/18")) return json(trace);
      if (url.startsWith("/api/admin/feedback?")) return json([{ ...BASE_FEEDBACK, status: "answer" }]);
      if (url.endsWith("/traces/9")) return json({ ...trace, id: 9, status: "answer" });
      return null;
    } });
    render(<AdminApp />);
    await openCases();
    const send = (value: string) => {
      fireEvent.change(screen.getByLabelText("Yêu cầu cho AI Agent"), { target: { value } });
      fireEvent.click(screen.getByRole("button", { name: "Gửi yêu cầu" }));
    };
    send("Trace lỗi");
    fireEvent.click(await screen.findByTitle("Trace lỗi"));
    await screen.findByText("Trace #18");
    expect(api.sent.some((r) => r.url.includes("status=error"))).toBe(true);
    send("Mở phản hồi");
    await waitFor(() => expect(api.sent.some((r) => r.url.includes("open_only=true"))).toBe(true));
    await screen.findByText("Feedback #3");
    send("Duyệt phiếu");
    fireEvent.click(await screen.findByRole("button", { name: "Mở biểu mẫu duyệt" }));
    const form = await screen.findByRole("form", { name: "Duyệt hoặc đính chính phiếu" });
    expect(document.activeElement === form).toBe(true);
    const contexts = api.sent.filter(r => r.url.endsWith("/companion/message")).map(r => bodyJson(r).context);
    expect(contexts[1]).toMatchObject({ active_tab: "traces", trace_id: 18, case_id: null });
    expect(contexts[2]).toMatchObject({ active_tab: "feedback", trace_id: 9,
      feedback_ref: { kind: "citation", id: 3 }, case_id: null });
    expect(api.sent.some(r => r.url.endsWith("/approve"))).toBe(false);
  });

  it("nhận snapshot trạng thái kết thúc thì đóng stream, không nối lại vô hạn", async () => {
    let status = "running";
    let streamCount = 0;
    const api = stubApi({
      detail: makeDetail({
        latest_run: makeRun({ id: 17, status: "running", engine_mode: "workflow", cost_usd: 0.01 }),
      }),
      handler: (req) => {
        if (req.url === "/api/admin/copilot/runs/17/stream") {
          streamCount += 1;
          status = "draft_ready";
          return sse(
            `event: snapshot\ndata: ${JSON.stringify({
              run: makeRun({
                id: 17, status: "draft_ready", engine_mode: "workflow", cost_usd: 0.03,
                step_count: 2, tool_call_count: 1,
              }),
              last_event_id: 4,
            })}\n\n`,
          );
        }
        if (urlIsDetail(req)) {
          return json(makeDetail({
            latest_run: makeRun({
              id: 17, status, engine_mode: "workflow", cost_usd: 0.03, step_count: 2, tool_call_count: 1,
            }),
          }));
        }
        return null;
      },
    });
    render(<AdminApp />);
    await openCases();
    await screen.findByText("Đã có nháp");
    await waitFor(() => expect(api.sent.filter(urlIsDetail)).toHaveLength(2));
    expect(streamCount).toBe(1);
    expect(api.sent.filter((r) => r.url.includes("/stream")).length).toBe(1);
  });
});

function urlIsDetail(req: Sent) {
  return req.method === "GET" && /^\/api\/admin\/copilot\/cases\/\d+$/.test(req.url);
}
