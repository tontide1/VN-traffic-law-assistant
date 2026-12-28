import { useEffect, useRef, type ReactNode } from "react";

export function Modal({ titleId, onClose, children, className, side = false }: {
  titleId: string;
  side?: boolean;
  onClose: () => void;
  children: ReactNode;
  className: string;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current!;
    if (dialog.showModal) dialog.showModal();
    else dialog.open = true;
    return () => dialog.close?.();
  }, []);
  return (
    <dialog ref={ref} aria-labelledby={titleId} onCancel={onClose}
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}
      className={`max-h-none bg-transparent p-0 text-ink backdrop:bg-[#2E3E58]/30 ${
        side ? "m-0 ml-auto max-w-full" : "m-auto max-w-[calc(100vw-24px)] rounded-2xl"
      }`}>
      <div className={className}>{children}</div>
    </dialog>
  );
}
