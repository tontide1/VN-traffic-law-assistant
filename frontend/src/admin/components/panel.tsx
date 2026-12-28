import { MoreHorizontal, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Modal } from "../../components/Modal";

/** Panel chi tiết trượt từ phải (phương án A): mở trên một lớp mờ, đóng bằng nút ✕,
 * Esc hoặc bấm nền. Nội dung do từng tab dựng; `footer` cho cụm nút hành động. */
export function DetailPanel({
  title,
  meta,
  onClose,
  footer,
  children,
}: {
  title: string;
  meta?: ReactNode;
  onClose: () => void;
  footer?: ReactNode;
  children: ReactNode;
}) {
  return (
    <Modal side titleId="admin-detail-title" onClose={onClose}
      className="flex h-dvh w-screen max-w-full flex-col border-l border-line bg-surface sm:w-[32rem]">
        <header className="flex items-start justify-between gap-3 border-b border-line px-5 pb-4 pt-5">
          <div className="min-w-0">
            <h2 id="admin-detail-title" className="truncate text-lg font-semibold text-ink">{title}</h2>
            {meta && <p className="mt-0.5 text-xs text-ink-mute">{meta}</p>}
          </div>
          <button type="button" onClick={onClose} aria-label="Đóng chi tiết"
            className="inline-flex size-10 shrink-0 items-center justify-center rounded-lg text-ink-mute hover:bg-surface-2 hover:text-ink">
            <X className="size-4" />
          </button>
        </header>
        <div className="flex-1 overflow-y-auto px-5 py-5">{children}</div>
        {footer && <footer className="border-t border-line px-5 py-4">{footer}</footer>}
    </Modal>
  );
}

/** Menu ⋯ của một dòng bảng: một dòng một menu, đóng khi bấm ra ngoài hoặc chọn mục. */
export function RowMenu({ label, items }: { label: string; items: { label: string; onClick: () => void; danger?: boolean }[] }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const outside = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("click", outside);
    return () => document.removeEventListener("click", outside);
  }, [open]);
  return (
    <div ref={ref} className="inline-flex flex-col items-start" onKeyDown={e => {
      if (e.key === "Escape" && open) {
        setOpen(false);
        ref.current?.querySelector("button")?.focus();
      }
    }}>
      <button type="button" aria-label={label} aria-expanded={open}
        onClick={(e) => { e.stopPropagation(); setOpen((o) => !o); }}
        className="inline-flex size-8 items-center justify-center rounded-lg text-ink-mute hover:bg-surface-2 hover:text-ink">
        <MoreHorizontal className="size-4" />
      </button>
      {open && (
        <div role="menu" className="min-w-40 rounded-xl border border-line-2 bg-surface p-1">
          {items.map((it) => (
            <button key={it.label} type="button" role="menuitem"
              onClick={() => { setOpen(false); it.onClick(); }}
              className={`flex min-h-9 w-full items-center rounded-xl px-3 text-left text-[13px] ${it.danger ? "text-err hover:bg-err-bg" : "text-ink-soft hover:bg-surface-2 hover:text-ink"}`}>
              {it.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
