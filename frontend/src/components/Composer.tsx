import { ArrowUp, Info } from "lucide-react";
import { useState } from "react";
import { rowsFor } from "../lib/composer";

interface Props {
  placeholder: string;
  busy: boolean;
  locked: boolean;
  onSend: (q: string) => void;
  onStop: () => void;
  note?: boolean;
  drafts?: Map<string, string>;
  draftId?: string;
  onDraftChange?: () => void;
}

export function Composer({ placeholder, busy, locked, onSend, onStop, note = true, drafts, draftId = "", onDraftChange }: Props) {
  const [v, setV] = useState(() => drafts?.get(draftId) ?? "");
  const submit = () => {
    const q = v.trim();
    if (!q || busy || locked) return;
    onSend(q);
    drafts?.delete(draftId);
    onDraftChange?.();
    setV("");
  };
  return (
    <>
      {/* Nút nằm trong luồng flex, không absolute: khi absolute thì đệm trên 25px dưới 17px (đo), nhìn lệch bốn phía. */}
      <div className={`relative w-full rounded-2xl border-[1.5px] border-line-3 p-3.5 sm:p-4 shadow-[var(--shadow-sm)] transition-[border-color,box-shadow] duration-200 focus-within:border-brand-500 focus-within:ring-[3px] focus-within:ring-[var(--ai-ring)] ${locked ? "bg-surface-2" : "bg-surface"}`}>
        <div className="flex items-end gap-2.5">
          <textarea
            value={v} rows={rowsFor(v)} disabled={locked} placeholder={placeholder} aria-label="Câu hỏi"
            onChange={(e) => {
              setV(e.target.value);
              if (e.target.value) drafts?.set(draftId, e.target.value);
              else drafts?.delete(draftId);
              onDraftChange?.();
            }}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); } }}
            className="flex-1 min-w-0 resize-none bg-transparent outline-none text-[15px] font-medium leading-6 text-ink disabled:cursor-not-allowed"
          />
          {busy ? (
            <button type="button" onClick={onStop} className="pressable shrink-0 h-10 pl-3.5 pr-4 rounded-xl bg-ink text-paper text-[13.5px] font-semibold flex items-center gap-2 shadow-[var(--shadow-xs)]">
              <span className="w-3 h-3 rounded-[3px] bg-paper" />Dừng tạo
            </button>
          ) : (
            <button type="button" onClick={submit} disabled={locked || !v.trim()} aria-label="Gửi câu hỏi"
              className="pressable shrink-0 w-10 h-10 rounded-full bg-brand-700 hover:bg-brand-600 text-white flex items-center justify-center shadow-[var(--shadow-xs)] disabled:bg-line-2 disabled:text-ink-ghost disabled:shadow-none disabled:cursor-not-allowed">
              <ArrowUp className="w-5 h-5 stroke-[2.5]" />
            </button>
          )}
        </div>
      </div>
      {note && (
        <p className="mt-2 flex items-center justify-center gap-1.5 text-[13px] leading-[1.5] text-ink-mute text-center">
          <Info className="w-3.5 h-3.5 text-ink-faint shrink-0" />
          <span>Thông tin tham khảo, không thay thế tư vấn pháp lý.</span>
        </p>
      )}
    </>
  );
}
