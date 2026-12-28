import { Check, Compass, Info, PencilLine, Scale, X } from "lucide-react";
import { Modal } from "./Modal";

export function GuideModal({ onClose }: { onClose: () => void }) {
  return (
      <Modal titleId="guide-title" onClose={onClose}
        className="w-[520px] max-w-full max-h-[90dvh] bg-surface rounded-xl flex flex-col overflow-hidden">
        <div className="px-5 sm:px-6 pt-5 pb-4 flex items-start justify-between border-b border-line">
          <div>
            <h2 id="guide-title" className="text-[19px] font-extrabold text-ink">Hướng dẫn sử dụng</h2>
          </div>
          <button type="button" onClick={onClose} aria-label="Đóng" className="w-8 h-8 rounded-lg flex items-center justify-center text-ink-faint"><X className="w-4 h-4" /></button>
        </div>
        <div className="px-5 sm:px-6 py-5 flex flex-col gap-5 text-[14px] leading-relaxed text-ink-soft overflow-y-auto">
          <section className="flex gap-3">
            <Compass className="w-5 h-5 text-ink-faint shrink-0 mt-0.5" />
            <div><h3 className="font-bold text-ink">Trợ lý trả lời được gì</h3>
              <p>Luật giao thông đường bộ Việt Nam, từ quy tắc lái xe đến mức phạt và thủ tục.</p></div>
          </section>
          <section className="flex gap-3">
            <PencilLine className="w-5 h-5 text-ink-faint shrink-0 mt-0.5" />
            <div className="flex-1"><h3 className="font-bold text-ink">Cách hỏi</h3>
              <p>Nêu rõ <b className="text-ink">loại xe</b> và <b className="text-ink">hành vi</b>. Mỗi lần hỏi một vấn đề.</p>
              <ul className="mt-2 flex flex-col gap-1 text-[13px]">
                <li className="flex items-center gap-2"><Check className="w-4 h-4 text-brand-500 shrink-0" /><span className="text-ink">“Xe máy vượt đèn đỏ bị phạt bao nhiêu?”</span></li>
              </ul></div>
          </section>
          <section className="flex gap-3">
            <Scale className="w-5 h-5 text-ink-faint shrink-0 mt-0.5" />
            <div className="flex-1"><h3 className="font-bold text-ink">Đọc câu trả lời</h3>
              <ul className="mt-1 flex flex-col gap-1.5">
                <li className="flex items-center gap-2"><span className="cite shrink-0"><span className="n">1</span>Điều 7</span>Bấm để xem nguyên văn điều khoản được trích.</li>
                <li className="flex items-center gap-2"><span className="num-warn px-1 shrink-0">07 ngày</span>Con số chưa đối chiếu được với nguyên văn — hãy tự kiểm tra.</li>
                <li className="flex items-center gap-2"><span className="w-2.5 h-2.5 rounded-full bg-[#F5B93B] mx-1 shrink-0" />Chế độ hạn chế: kết quả tra cứu có thể thiếu.</li>
              </ul></div>
          </section>
          <section className="flex gap-3 rounded-xl bg-surface-2 border border-line p-3">
            <Info className="w-4 h-4 text-ink-faint shrink-0 mt-0.5" />
            <p className="text-[13px]">Câu trả lời không thay thế tư vấn pháp lý. Hệ thống lưu câu hỏi để cải thiện chất lượng và gắn với email nếu bạn đăng nhập.</p>
          </section>
        </div>
      </Modal>
  );
}
