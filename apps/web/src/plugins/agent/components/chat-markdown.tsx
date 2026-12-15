import { Fragment, useState, type ReactNode } from 'react';

type Align = 'left' | 'center' | 'right';
type BubbleVariant = 'agent' | 'user';

function isSafeHref(raw: string): boolean {
  const href = raw.trim();
  if (!href) return false;
  if (href.startsWith('/') && !href.startsWith('//')) return true;
  try {
    const parsed = new URL(href);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:';
  } catch {
    return false;
  }
}

const INLINE_RE =
  /(`[^`\n]+`|\[[^\]\n]+\]\([^)\n]+\)|https?:\/\/[^\s<>()]+|\*\*\*[^*\n]+\*\*\*|___[^_\n]+___|\*\*[^*\n]+\*\*|__[^_\n]+__|~~[^~\n]+~~|\*[^*\s][^*\n]*\*|(?<![A-Za-z0-9_])_[^_\s][^_\n]*_(?![A-Za-z0-9_]))/g;

function renderInline(text: string, variant: BubbleVariant): ReactNode[] {
  const isUser = variant === 'user';
  const out: ReactNode[] = [];
  let last = 0;
  let k = 0;
  for (const match of text.matchAll(INLINE_RE)) {
    const idx = match.index ?? 0;
    if (idx > last) {
      out.push(<Fragment key={`t-${k++}`}>{text.slice(last, idx)}</Fragment>);
    }
    const tok = match[0];
    if (tok.startsWith('`') && tok.endsWith('`') && tok.length > 2) {
      out.push(
        <code
          key={`c-${k++}`}
          className="rounded px-1 py-0.5 font-mono text-xs"
          style={
            isUser
              ? { background: 'rgba(255,255,255,0.18)', border: '1px solid rgba(255,255,255,0.3)', color: 'inherit' }
              : { background: 'var(--color-surface)', border: '1px solid var(--color-border)', color: 'var(--color-ink)' }
          }
        >
          {tok.slice(1, -1)}
        </code>,
      );
    } else if (tok.startsWith('[') && tok.includes('](') && tok.endsWith(')')) {
      const split = tok.indexOf('](');
      const label = tok.slice(1, split);
      const href = tok.slice(split + 2, -1).trim();
      if (isSafeHref(href)) {
        const external = href.startsWith('http://') || href.startsWith('https://');
        out.push(
          <a
            key={`a-${k++}`}
            href={href}
            className="underline font-medium"
            style={{ color: isUser ? 'inherit' : 'var(--color-accent)' }}
            {...(external ? { target: '_blank', rel: 'noopener noreferrer' } : {})}
          >
            {label}
          </a>,
        );
      } else {
        out.push(<Fragment key={`u-${k++}`}>{label}</Fragment>);
      }
    } else if (tok.startsWith('http://') || tok.startsWith('https://')) {
      const trailingMatch = tok.match(/[.,;:!?]+$/);
      const cleanUrl = trailingMatch ? tok.slice(0, -trailingMatch[0].length) : tok;
      const trailing = trailingMatch ? trailingMatch[0] : '';
      if (isSafeHref(cleanUrl)) {
        out.push(
          <Fragment key={`au-${k++}`}>
            <a
              href={cleanUrl}
              className="underline font-medium break-all"
              style={{ color: isUser ? 'inherit' : 'var(--color-accent)' }}
              target="_blank"
              rel="noopener noreferrer"
            >
              {cleanUrl}
            </a>
            {trailing}
          </Fragment>,
        );
      } else {
        out.push(<Fragment key={`ar-${k++}`}>{tok}</Fragment>);
      }
    } else if (
      (tok.startsWith('***') && tok.endsWith('***') && tok.length > 6) ||
      (tok.startsWith('___') && tok.endsWith('___') && tok.length > 6)
    ) {
      out.push(
        <strong key={`bi-${k++}`} className="font-semibold">
          <em>{tok.slice(3, -3)}</em>
        </strong>,
      );
    } else if (
      (tok.startsWith('**') && tok.endsWith('**') && tok.length > 4) ||
      (tok.startsWith('__') && tok.endsWith('__') && tok.length > 4)
    ) {
      out.push(
        <strong key={`b-${k++}`} className="font-semibold">
          {renderInline(tok.slice(2, -2), variant)}
        </strong>,
      );
    } else if (tok.startsWith('~~') && tok.endsWith('~~') && tok.length > 4) {
      out.push(<del key={`s-${k++}`}>{renderInline(tok.slice(2, -2), variant)}</del>);
    } else if (
      (tok.startsWith('*') && tok.endsWith('*') && tok.length > 2) ||
      (tok.startsWith('_') && tok.endsWith('_') && tok.length > 2)
    ) {
      out.push(<em key={`i-${k++}`}>{renderInline(tok.slice(1, -1), variant)}</em>);
    } else {
      out.push(<Fragment key={`r-${k++}`}>{tok}</Fragment>);
    }
    last = idx + tok.length;
  }
  if (last < text.length) {
    out.push(<Fragment key={`e-${k++}`}>{text.slice(last)}</Fragment>);
  }
  return out;
}

function CodeBlock({ code, lang, variant }: { code: string; lang: string; variant: BubbleVariant }) {
  const [copied, setCopied] = useState(false);
  const isUser = variant === 'user';

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard unavailable in restricted context.
    }
  }

  return (
    <div
      className="my-1.5 overflow-hidden rounded-md border"
      style={
        isUser
          ? { background: 'rgba(0,0,0,0.2)', borderColor: 'rgba(255,255,255,0.25)', color: 'inherit' }
          : { background: 'var(--color-surface)', borderColor: 'var(--color-border)', color: 'var(--color-ink)' }
      }
    >
      <div
        className="flex items-center justify-between gap-2 border-b px-2.5 py-1 text-xs"
        style={
          isUser
            ? { borderColor: 'rgba(255,255,255,0.2)', background: 'rgba(0,0,0,0.12)' }
            : { borderColor: 'var(--color-border)', background: 'var(--color-surface-muted)' }
        }
      >
        <span className="font-mono opacity-80">{lang || 'code'}</span>
        <button
          type="button"
          className="rounded px-1.5 py-0.5 text-xs font-semibold hover:underline"
          style={{ color: 'inherit' }}
          onClick={() => void handleCopy()}
        >
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
      <pre className="overflow-x-auto p-2.5 font-mono text-xs">
        <code>{code}</code>
      </pre>
    </div>
  );
}

const HR_RE = /^\s*(?:[-*_]\s*){3,}$/;
const HEADING_RE = /^(#{1,6})\s+(.+)$/;
const UL_RE = /^(\s*)[-*+•]\s+(.*)$/;
const OL_RE = /^(\s*)\d+[.)]\s+(.*)$/;
const QUOTE_RE = /^\s*>\s?(.*)$/;
const TABLE_SEP_RE = /^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$/;

function splitTableRow(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, '').replace(/\|$/, '');
  return trimmed.split(/(?<!\\)\|/).map((cell) => cell.replace(/\\\|/g, '|').trim());
}

function parseTableAlignments(sepLine: string, count: number): Align[] {
  const cells = splitTableRow(sepLine);
  return Array.from({ length: count }, (_, idx) => {
    const raw = (cells[idx] ?? '').trim();
    if (raw.startsWith(':') && raw.endsWith(':')) return 'center';
    if (raw.endsWith(':')) return 'right';
    return 'left';
  });
}

function isBlockStart(lines: string[], idx: number): boolean {
  const line = lines[idx];
  if (!line.trim()) return true;
  if (line.trim().startsWith('```')) return true;
  if (HR_RE.test(line)) return true;
  if (HEADING_RE.test(line)) return true;
  if (QUOTE_RE.test(line)) return true;
  if (UL_RE.test(line) || OL_RE.test(line)) return true;
  if (line.includes('|') && idx + 1 < lines.length && TABLE_SEP_RE.test(lines[idx + 1])) return true;
  return false;
}

// Safe, zero-HTML-injection Markdown renderer (GFM tables, lists, rules, links, autolinks, quotes, code).
export function ChatMarkdown({ text, variant = 'agent' }: { text: string; variant?: BubbleVariant }) {
  if (!text) return <p />;
  const isUser = variant === 'user';
  if (!/[*#_~`|>[\]\n]|https?:\/\/|^\s*[-+•\d]/m.test(text)) {
    return <p className="whitespace-pre-wrap break-words leading-relaxed">{text}</p>;
  }

  const lines = text.replace(/\r\n/g, '\n').split('\n');
  const blocks: ReactNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    if (line.trim().startsWith('```')) {
      const lang = line.trim().slice(3).trim();
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      blocks.push(<CodeBlock key={`code-${i}`} code={codeLines.join('\n')} lang={lang} variant={variant} />);
      continue;
    }

    if (!line.trim()) {
      i += 1;
      continue;
    }

    if (HR_RE.test(line)) {
      blocks.push(
        <hr
          key={`hr-${i}`}
          className="my-2 border-t"
          style={{ borderColor: isUser ? 'rgba(255,255,255,0.3)' : 'var(--color-border)' }}
        />,
      );
      i += 1;
      continue;
    }

    if (line.includes('|') && i + 1 < lines.length && TABLE_SEP_RE.test(lines[i + 1])) {
      const headers = splitTableRow(line);
      const alignments = parseTableAlignments(lines[i + 1], headers.length);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        rows.push(splitTableRow(lines[i]));
        i += 1;
      }
      blocks.push(
        <div
          key={`tbl-${i}`}
          className="my-2 overflow-x-auto rounded-md border border-border"
          style={{ background: 'var(--color-surface)', color: 'var(--color-ink)' }}
        >
          <table className="w-full border-collapse text-xs">
            <thead>
              <tr className="border-b border-border" style={{ background: 'var(--color-surface-muted)' }}>
                {headers.map((h, ci) => (
                  <th
                    key={ci}
                    className="px-2.5 py-1.5 font-semibold text-ink"
                    style={{ textAlign: alignments[ci] ?? 'left' }}
                  >
                    {renderInline(h, 'agent')}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, ri) => (
                <tr key={ri} className="border-b border-border last:border-b-0">
                  {headers.map((_, ci) => (
                    <td
                      key={ci}
                      className="px-2.5 py-1.5 align-top break-words"
                      style={{ textAlign: alignments[ci] ?? 'left' }}
                    >
                      {renderInline(row[ci] ?? '', 'agent')}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      continue;
    }

    const heading = line.match(HEADING_RE);
    if (heading) {
      const level = heading[1].length;
      const sizeClass = level <= 2 ? 'text-sm font-bold' : 'text-[13px] font-semibold';
      blocks.push(
        <p
          key={`h-${i}`}
          className={`mt-2 first:mt-0 leading-snug ${isUser ? '' : 'text-ink'} ${sizeClass}`}
        >
          {renderInline(heading[2].replace(/\s+#+\s*$/, '').trim(), variant)}
        </p>,
      );
      i += 1;
      continue;
    }

    if (QUOTE_RE.test(line)) {
      const quoteLines: string[] = [];
      while (i < lines.length && QUOTE_RE.test(lines[i])) {
        quoteLines.push(lines[i].replace(QUOTE_RE, '$1'));
        i += 1;
      }
      blocks.push(
        <blockquote
          key={`bq-${i}`}
          className={`my-1.5 border-s-2 ps-3 whitespace-pre-wrap break-words leading-relaxed ${
            isUser ? 'opacity-90' : 'border-border text-muted'
          }`}
          style={isUser ? { borderColor: 'rgba(255,255,255,0.45)' } : undefined}
        >
          {renderInline(quoteLines.join('\n'), variant)}
        </blockquote>,
      );
      continue;
    }

    if (UL_RE.test(line)) {
      const items: Array<{ text: string; nested: boolean }> = [];
      const baseIndent = (line.match(UL_RE)?.[1] ?? '').length;
      while (i < lines.length && UL_RE.test(lines[i])) {
        const m = lines[i].match(UL_RE)!;
        items.push({ text: m[2], nested: m[1].length > baseIndent + 1 });
        i += 1;
      }
      blocks.push(
        <ul key={`ul-${i}`} className="my-1.5 list-disc space-y-1 ps-4 leading-relaxed">
          {items.map((item, j) => (
            <li key={j} className={`break-words ${item.nested ? 'ms-4 list-[circle]' : ''}`}>
              {renderInline(item.text, variant)}
            </li>
          ))}
        </ul>,
      );
      continue;
    }

    if (OL_RE.test(line)) {
      const items: string[] = [];
      while (i < lines.length && OL_RE.test(lines[i])) {
        items.push(lines[i].replace(OL_RE, '$2'));
        i += 1;
      }
      blocks.push(
        <ol key={`ol-${i}`} className="my-1.5 list-decimal space-y-1 ps-4 leading-relaxed">
          {items.map((item, j) => <li key={j} className="break-words">{renderInline(item, variant)}</li>)}
        </ol>,
      );
      continue;
    }

    const paraLines: string[] = [line];
    i += 1;
    while (i < lines.length && !isBlockStart(lines, i)) {
      paraLines.push(lines[i]);
      i += 1;
    }
    blocks.push(
      <p key={`p-${i}`} className="my-1 first:mt-0 last:mb-0 whitespace-pre-wrap break-words leading-relaxed">
        {renderInline(paraLines.join('\n'), variant)}
      </p>,
    );
  }

  return <div className="space-y-1.5">{blocks}</div>;
}
