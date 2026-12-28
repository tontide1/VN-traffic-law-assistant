import type { ReactNode } from "react";

/** Render Markdown (kể cả bảng GFM, code block, blockquote, danh sách, inline) bằng React node thuần. */

const INLINE_RE = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^)\s]+\)|\*[^*\n]+\*)/g;
const TABLE_SEP_RE = /^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$/;
const HR_RE = /^(-{3,}|\*{3,}|_{3,})$/;

function renderInline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let key = 0;
  for (const m of text.matchAll(INLINE_RE)) {
    const idx = m.index ?? 0;
    if (idx > last) out.push(text.slice(last, idx));
    const tok = m[0];
    if (tok.startsWith("**") && tok.endsWith("**")) {
      out.push(<strong key={key++} className="font-bold text-ink">{tok.slice(2, -2)}</strong>);
    } else if (tok.startsWith("`") && tok.endsWith("`")) {
      out.push(
        <code key={key++} className="code rounded bg-surface-2 border border-line px-1.5 py-0.5 text-[12.5px] text-ink">
          {tok.slice(1, -1)}
        </code>,
      );
    } else if (tok.startsWith("[")) {
      const sep = tok.indexOf("](");
      const label = tok.slice(1, sep);
      const href = tok.slice(sep + 2, -1);
      out.push(
        <a key={key++} href={href} target="_blank" rel="noreferrer" className="font-semibold text-brand-600 underline decoration-brand-400/60 hover:text-brand-700">
          {label}
        </a>,
      );
    } else if (tok.startsWith("*") && tok.endsWith("*")) {
      out.push(<em key={key++}>{tok.slice(1, -1)}</em>);
    }
    last = idx + tok.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

function splitTableRow(line: string): string[] {
  let s = line.trim();
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|")) s = s.slice(0, -1);
  return s.split("|").map((c) => c.trim());
}

function parseAligns(sepLine: string): ("left" | "center" | "right")[] {
  return splitTableRow(sepLine).map((cell) => {
    const left = cell.startsWith(":");
    const right = cell.endsWith(":");
    if (left && right) return "center";
    if (right) return "right";
    return "left";
  });
}

function isTableStart(lines: string[], idx: number): boolean {
  if (idx + 1 >= lines.length) return false;
  const header = lines[idx].trim();
  const sep = lines[idx + 1].trim();
  return header.includes("|") && TABLE_SEP_RE.test(sep);
}

type Block =
  | { kind: "heading"; level: 1 | 2 | 3 | 4; text: string }
  | { kind: "ul"; items: string[] }
  | { kind: "ol"; items: string[] }
  | { kind: "table"; headers: string[]; aligns: ("left" | "center" | "right")[]; rows: string[][] }
  | { kind: "code"; lang: string; content: string }
  | { kind: "quote"; lines: string[] }
  | { kind: "hr" }
  | { kind: "p"; lines: string[] };

function isSpecialLine(lines: string[], idx: number): boolean {
  const t = lines[idx].trim();
  if (!t) return true;
  if (/^#{1,4}\s+/.test(t)) return true;
  if (/^[-*•]\s+/.test(t)) return true;
  if (/^\d+\.\s+/.test(t)) return true;
  if (t.startsWith("```")) return true;
  if (t.startsWith(">")) return true;
  if (HR_RE.test(t)) return true;
  if (isTableStart(lines, idx)) return true;
  return false;
}

function parseBlocks(src: string): Block[] {
  const lines = src.replace(/\r\n/g, "\n").split("\n");
  const blocks: Block[] = [];
  let i = 0;

  while (i < lines.length) {
    const trimmed = lines[i].trim();
    if (!trimmed) {
      i += 1;
      continue;
    }

    if (trimmed.startsWith("```")) {
      const lang = trimmed.slice(3).trim();
      const buf: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        buf.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      blocks.push({ kind: "code", lang, content: buf.join("\n") });
      continue;
    }

    if (HR_RE.test(trimmed)) {
      blocks.push({ kind: "hr" });
      i += 1;
      continue;
    }

    const h = /^(#{1,4})\s+(.+)$/.exec(trimmed);
    if (h) {
      blocks.push({ kind: "heading", level: h[1].length as 1 | 2 | 3 | 4, text: h[2].trim() });
      i += 1;
      continue;
    }

    if (isTableStart(lines, i)) {
      const headers = splitTableRow(lines[i]);
      const aligns = parseAligns(lines[i + 1]);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().includes("|") && !TABLE_SEP_RE.test(lines[i].trim())) {
        rows.push(splitTableRow(lines[i]));
        i += 1;
      }
      blocks.push({ kind: "table", headers, aligns, rows });
      continue;
    }

    if (trimmed.startsWith(">")) {
      const qLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        qLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i += 1;
      }
      blocks.push({ kind: "quote", lines: qLines });
      continue;
    }

    if (/^[-*•]\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^[-*•]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*•]\s+/, ""));
        i += 1;
      }
      blocks.push({ kind: "ul", items });
      continue;
    }

    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s+/, ""));
        i += 1;
      }
      blocks.push({ kind: "ol", items });
      continue;
    }

    const para: string[] = [];
    while (i < lines.length && !isSpecialLine(lines, i)) {
      para.push(lines[i].trim());
      i += 1;
    }
    if (para.length) blocks.push({ kind: "p", lines: para });
  }

  return blocks;
}

const alignClass = (a: "left" | "center" | "right" | undefined) =>
  a === "right" ? "text-right" : a === "center" ? "text-center" : "text-left";

export function MarkdownText({ text }: { text: string }) {
  const blocks = parseBlocks(text);
  return (
    <div className="space-y-2.5 text-[14px] leading-relaxed text-ink-body [overflow-wrap:anywhere]">
      {blocks.map((b, idx) => {
        if (b.kind === "heading") {
          const cls =
            b.level === 1
              ? "text-[16px] font-extrabold text-ink pt-1"
              : b.level === 2
                ? "text-[15px] font-bold text-ink pt-1"
                : "text-[14px] font-bold text-ink pt-0.5";
          return <h3 key={idx} className={cls}>{renderInline(b.text)}</h3>;
        }
        if (b.kind === "hr") {
          return <hr key={idx} className="border-line my-2" />;
        }
        if (b.kind === "code") {
          return (
            <pre key={idx} className="code overflow-x-auto rounded-lg border border-line bg-surface-2 p-2.5 text-[12.5px] leading-snug text-ink">
              <code>{b.content}</code>
            </pre>
          );
        }
        if (b.kind === "quote") {
          return (
            <blockquote key={idx} className="border-l-3 border-brand-400 bg-surface-2/60 rounded-r-lg px-3 py-1.5 text-ink-soft">
              {b.lines.map((line, j) => (
                <span key={j}>
                  {j > 0 && <br />}
                  {renderInline(line)}
                </span>
              ))}
            </blockquote>
          );
        }
        if (b.kind === "table") {
          return (
            <div key={idx} className="overflow-x-auto rounded-xl border border-line-2 bg-surface">
              <table className="w-full border-collapse text-[13px] tabular-nums">
                <thead className="bg-surface-2 border-b border-line-2">
                  <tr>
                    {b.headers.map((h, ci) => (
                      <th key={ci} className={`px-3 py-2 font-bold text-ink ${alignClass(b.aligns[ci])}`}>
                        {renderInline(h)}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {b.rows.map((r, ri) => (
                    <tr key={ri} className="hover:bg-surface-2/60">
                      {b.headers.map((_, ci) => (
                        <td key={ci} className={`px-3 py-1.5 text-ink-body ${alignClass(b.aligns[ci])}`}>
                          {renderInline(r[ci] ?? "")}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }
        if (b.kind === "ul") {
          return (
            <ul key={idx} className="list-disc space-y-1 pl-5 marker:text-brand-500">
              {b.items.map((it, j) => <li key={j}>{renderInline(it)}</li>)}
            </ul>
          );
        }
        if (b.kind === "ol") {
          return (
            <ol key={idx} className="list-decimal space-y-1 pl-5 marker:font-semibold marker:text-ink-mute">
              {b.items.map((it, j) => <li key={j}>{renderInline(it)}</li>)}
            </ol>
          );
        }
        return (
          <p key={idx}>
            {b.lines.map((line, j) => (
              <span key={j}>
                {j > 0 && <br />}
                {renderInline(line)}
              </span>
            ))}
          </p>
        );
      })}
    </div>
  );
}
