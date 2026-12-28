import { X } from "lucide-react";
import type { ReactNode } from "react";
import { Modal } from "./Modal";

/** Panel chi tiết trượt từ phải (dùng chung cho chat): mở trên một lớp mờ, đóng bằng
 * nút ✕, Esc hoặc bấm nền. Chat tự có bản riêng — không import từ admin. */
export function SidePanel({
  title,
  meta,
  wide = false,
  onClose,
  children,
}: {
  title: ReactNode;
  meta?: ReactNode;
  /** Văn bản pháp luật đọc dài: panel rộng hơn để đỡ gãy dòng. */
  wide?: boolean;
  onClose: () => void;
  children: ReactNode;
}) {
  return (
    <Modal side titleId="document-title" onClose={onClose}
      className={`flex h-dvh w-screen max-w-full flex-col border-l border-line bg-surface ${wide ? "sm:w-[44rem]" : "sm:w-[34rem]"}`}>
        <header className="flex items-start justify-between gap-3 border-b border-line px-5 pb-4 pt-5">
          <div className="min-w-0">
            <h2 id="document-title" className="line-clamp-3 text-[16px] font-bold text-ink">{title}</h2>
            {meta && <p className="mt-0.5 text-[13px] text-ink-mute">{meta}</p>}
          </div>
          <button type="button" onClick={onClose} aria-label="Đóng chi tiết"
            className="inline-flex size-10 shrink-0 items-center justify-center rounded-lg text-ink-mute hover:bg-surface-2 hover:text-ink">
            <X className="size-4" />
          </button>
        </header>
        <div className="flex-1 overflow-y-auto px-5 py-4">{children}</div>
    </Modal>
  );
}
