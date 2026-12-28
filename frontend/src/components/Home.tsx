import type { ReactNode } from "react";
import { ArrowUpRight } from "lucide-react";
import { Logo } from "./ui";

const questions = [
  "Đi xe máy không đội mũ bị phạt bao nhiêu?",
  "Được bấm còi khi nào trong khu dân cư?",
  "Tra cứu phạt nguội ở đâu?",
];

export function Home({ onAsk, disabled, composer }: { onAsk: (q: string) => void; disabled: boolean; composer: ReactNode }) {
  return (
    <>
      <div className="flex flex-col items-center text-center mt-6 sm:mt-10 mb-7">
        <Logo />
        <h1 className="mt-4 text-[28px] sm:text-[34px] font-extrabold tracking-[-0.025em] text-ink leading-tight">Trợ lý luật giao thông</h1>
      </div>
      <div className="w-full">{composer}</div>
      <div className="home-suggest">
        {questions.map((q) => (
          <button key={q} type="button" disabled={disabled} onClick={() => onAsk(q)} className="qrow">
            <span className="qtext">{q}</span>
            <ArrowUpRight className="w-4 h-4 ml-auto shrink-0 text-ink-faint" aria-hidden />
          </button>
        ))}
      </div>
    </>
  );
}
