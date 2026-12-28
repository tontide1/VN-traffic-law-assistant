import { ArrowRight, ArrowUpRight, BookOpen, CheckCircle2, Moon, Scale, ShieldCheck, Sun } from "lucide-react";
import { Logo } from "./ui";

const SAMPLE_QUESTIONS = [
  "Vượt đèn đỏ bằng xe máy bị phạt bao nhiêu và trừ mấy điểm?",
  "Nồng độ cồn mức nào bị tước giấy phép lái xe?",
  "Biển báo P.130 và P.131 khác nhau thế nào?",
  "Đổi giấy phép lái xe cần hồ sơ gì?",
];

const FEATURES = [
  {
    icon: Scale,
    title: "Trích dẫn điều khoản xác thực",
    desc: "Mỗi câu trả lời gắn mã trích dẫn mở thẳng tới nguyên văn điều, khoản, điểm.",
  },
  {
    icon: BookOpen,
    title: "Tra cứu văn bản & biển báo",
    desc: "Tìm nhanh mức phạt, quy định trừ điểm GPLX và quy chuẩn QCVN 41:2024/BGTVT.",
  },
  {
    icon: ShieldCheck,
    title: "Đối chiếu số liệu tự động",
    desc: "Tự kiểm tra mức tiền phạt, thời hạn với văn bản gốc và cảnh báo khi chưa khớp.",
  },
] as const;

const CORPUS_DOCS = [
  "Luật 36/2024/QH15",
  "Nghị định 168/2024/NĐ-CP",
  "QCVN 41:2024/BGTVT",
  "Thông tư hướng dẫn hiện hành",
];

interface Props {
  dark: boolean;
  onTheme: (e: { clientX: number; clientY: number }) => void;
  onStartChat: () => void;
  onAskSample: (question: string) => void;
  onOpenDocuments: () => void;
}

export function LandingPage({ dark, onTheme, onStartChat, onAskSample, onOpenDocuments }: Props) {
  return (
    <div className="min-h-dvh w-full bg-dot-grid text-ink-soft flex flex-col">
      {/* Thanh điều hướng một dòng gọn */}
      <header className="sticky top-0 z-20 border-b border-line/80 bg-paper/90 backdrop-blur-md">
        <div className="mx-auto flex h-16 max-w-5xl items-center justify-between gap-3 px-4 sm:px-6">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="flex size-9 shrink-0 items-center justify-center rounded-xl bg-ink shadow-[var(--shadow-xs)]">
              <Logo size={26} compact />
            </div>
            <span className="truncate text-[16px] font-extrabold tracking-[-0.02em] text-ink">
              Trợ lý luật giao thông
            </span>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            <button
              type="button"
              onClick={onOpenDocuments}
              className="pressable inline-flex h-10 items-center gap-2 rounded-xl border-[1.5px] border-line-3 bg-surface px-3.5 text-[14px] font-semibold text-ink-soft hover:border-brand-400 hover:text-ink"
            >
              <BookOpen className="size-4 text-brand-600" />
              <span className="hidden sm:inline">Văn bản pháp luật</span>
            </button>
            <button
              type="button"
              onClick={onTheme}
              aria-label="Chuyển chế độ giao diện"
              title="Chuyển chế độ giao diện"
              className="pressable inline-flex size-10 items-center justify-center rounded-xl border-[1.5px] border-line-3 bg-surface text-ink-mute hover:border-brand-400 hover:text-ink"
            >
              {dark ? <Moon className="size-4" /> : <Sun className="size-4" />}
            </button>
            <button
              type="button"
              onClick={onStartChat}
              className="pressable hidden sm:inline-flex h-10 items-center gap-1.5 rounded-xl bg-brand-700 px-4 text-[14px] font-semibold text-white shadow-[var(--shadow-sm)] hover:bg-brand-600"
            >
              <span>Vào trò chuyện</span>
              <ArrowRight className="size-4" />
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-5xl flex-1 flex-col px-4 sm:px-6 pb-14 pt-10 sm:pt-16">
        {/* Hero */}
        <section className="mx-auto flex max-w-3xl flex-col items-center text-center animate-tab-in">
          <div className="mb-5">
            <Logo size={76} />
          </div>
          <h1 className="text-[32px] sm:text-[46px] font-extrabold tracking-[-0.03em] leading-[1.12] text-ink text-balance">
            Tra cứu luật giao thông, trích dẫn nguyên văn
          </h1>
          <p className="mt-4 max-w-2xl text-[16px] sm:text-[17px] leading-[1.65] text-ink-mute">
            Hỏi đáp Luật 36/2024/QH15, Nghị định 168/2024/NĐ-CP và QCVN 41:2024/BGTVT với đối chiếu trực tiếp từng điều, khoản, điểm.
          </p>

          <div className="mt-7 flex flex-wrap items-center justify-center gap-3">
            <button
              type="button"
              onClick={onStartChat}
              className="pressable inline-flex h-12 items-center gap-2 rounded-xl bg-brand-700 px-6 text-[15.5px] font-bold text-white shadow-[var(--shadow-md)] hover:bg-brand-600"
            >
              <span>Bắt đầu trò chuyện</span>
              <ArrowRight className="size-4 stroke-[2.5]" />
            </button>
            <button
              type="button"
              onClick={onOpenDocuments}
              className="pressable inline-flex h-12 items-center gap-2 rounded-xl border-[1.5px] border-line-3 bg-surface px-5 text-[15px] font-semibold text-ink hover:border-brand-400 hover:bg-brand-50"
            >
              <BookOpen className="size-4 text-brand-600" />
              <span>Tra cứu văn bản</span>
            </button>
          </div>
        </section>

        {/* Câu hỏi mẫu bấm vào mở thẳng Webchat */}
        <section aria-labelledby="sample-heading" className="mx-auto mt-10 w-full max-w-3xl animate-slide-up">
          <div className="rounded-2xl border-[1.5px] border-line-2 bg-surface/95 p-4 sm:p-5 shadow-[var(--shadow-sm)]">
            <h2 id="sample-heading" className="text-[14px] font-bold text-ink mb-3">
              Thử hỏi nhanh
            </h2>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
              {SAMPLE_QUESTIONS.map((q) => (
                <button
                  key={q}
                  type="button"
                  onClick={() => onAskSample(q)}
                  className="pressable group flex items-start justify-between gap-2.5 rounded-xl border border-line bg-paper px-3.5 py-3 text-left text-[14.5px] font-medium leading-snug text-ink-body hover:border-brand-400 hover:bg-brand-50/70 hover:text-ink"
                >
                  <span>{q}</span>
                  <ArrowUpRight className="size-4 shrink-0 mt-0.5 text-ink-faint transition-transform duration-150 group-hover:translate-x-0.5 group-hover:-translate-y-0.5 group-hover:text-brand-600" />
                </button>
              ))}
            </div>
          </div>
        </section>

        {/* Tính năng cốt lõi */}
        <section aria-label="Tính năng chính" className="mt-12 grid grid-cols-1 md:grid-cols-3 gap-4 sm:gap-5">
          {FEATURES.map(({ icon: Icon, title, desc }) => (
            <div
              key={title}
              className="rounded-2xl border border-line-2 bg-surface p-5 shadow-[var(--shadow-xs)] flex flex-col gap-2.5"
            >
              <div className="flex size-10 items-center justify-center rounded-xl border border-brand-200 bg-brand-50 text-brand-700">
                <Icon className="size-5" />
              </div>
              <h3 className="text-[16px] font-bold text-ink leading-snug">{title}</h3>
              <p className="text-[14.5px] leading-[1.6] text-ink-mute">{desc}</p>
            </div>
          ))}
        </section>

        {/* Nguồn văn bản chính thức */}
        <section aria-label="Nguồn dữ liệu pháp lý" className="mt-10 border-t border-line pt-6 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-[13.5px] font-medium text-ink-soft">
            {CORPUS_DOCS.map((doc) => (
              <span key={doc} className="inline-flex items-center gap-1.5">
                <CheckCircle2 className="size-4 text-ok shrink-0" />
                {doc}
              </span>
            ))}
          </div>
          <p className="text-[13px] text-ink-mute">
            Thông tin tham khảo, đối chiếu trực tiếp với văn bản gốc.
          </p>
        </section>
      </main>
    </div>
  );
}
