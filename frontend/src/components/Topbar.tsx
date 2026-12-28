import { BookOpen, CircleHelp, Home, Menu, Moon, PanelLeftClose, PanelLeftOpen, Sun } from "lucide-react";
interface Props { title: string | null; dark: boolean; onGuide: () => void; onTheme: (e: { clientX: number; clientY: number }) => void; onMenu: () => void; onDocuments: () => void; onLanding?: () => void; sidebarOpen?: boolean; onSidebar?: () => void }

export function Topbar({ title, dark, onGuide, onTheme, onMenu, onDocuments, onLanding, sidebarOpen, onSidebar }: Props) {
  // h-9 cho mọi nút cùng hàng: trước đây nút chữ 34px đứng cạnh nút icon 36px.
  const btn = "pressable inline-flex items-center gap-2 h-9 px-3 rounded-xl border-[1.5px] border-line-3 bg-surface/95 shadow-[var(--shadow-xs)] hover:shadow-[var(--shadow-sm)] text-[13.5px] font-semibold text-ink-soft hover:border-brand-400 hover:text-ink";
  const iconBtn = "pressable w-9 h-9 rounded-xl border-[1.5px] border-line-3 bg-surface/95 shadow-[var(--shadow-xs)] hover:shadow-[var(--shadow-sm)] text-ink-mute hover:border-brand-400 hover:text-ink items-center justify-center shrink-0";
  return (
    <header className="h-14 px-3 sm:px-6 flex items-center justify-between gap-2 shrink-0 z-10">
      <div className="flex items-center gap-2 min-w-0">
        {onSidebar && (
          <button
            type="button"
            onClick={onSidebar}
            className={`hidden lg:inline-flex ${iconBtn}`}
            aria-label={sidebarOpen ? "Ẩn thanh bên" : "Hiện thanh bên"}
            title={sidebarOpen ? "Ẩn thanh bên" : "Hiện thanh bên"}
          >
            {sidebarOpen ? <PanelLeftClose className="w-4 h-4" /> : <PanelLeftOpen className="w-4 h-4" />}
          </button>
        )}
        <button type="button" onClick={onMenu} className={`lg:hidden flex ${iconBtn}`} aria-label="Mở thanh bên"><Menu className="w-4 h-4" /></button>
        {title && <span className="text-[15px] font-semibold text-ink truncate">{title}</span>}
      </div>
      <div className="flex items-center gap-2 shrink-0">
        {onLanding && (
          <button type="button" onClick={onLanding} aria-label="Trang giới thiệu" title="Trang giới thiệu" className={btn}>
            <Home className="w-4 h-4 text-ink-faint" /><span className="hidden md:inline">Giới thiệu</span>
          </button>
        )}
        <button type="button" onClick={onDocuments} aria-label="Văn bản pháp luật" className={btn}><BookOpen className="w-4 h-4 text-ink-faint" /><span className="hidden sm:inline">Văn bản pháp luật</span></button>
        <button type="button" onClick={onGuide} aria-label="Hướng dẫn" className={btn}><CircleHelp className="w-4 h-4 text-ink-faint" /><span className="hidden sm:inline">Hướng dẫn</span></button>
        <button type="button" onClick={onTheme} className={`flex ${iconBtn}`} title="Chuyển chế độ giao diện" aria-label="Chuyển chế độ giao diện">{dark ? <Moon className="w-4 h-4" /> : <Sun className="w-4 h-4" />}</button>
      </div>
    </header>
  );
}
