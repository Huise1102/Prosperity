import { Fragment, useState } from "react";
import type { ReactNode } from "react";

/**
 * 极简 Markdown 渲染：代码块 / 标题 / 列表 / 引用 / 粗体 / 行内代码 / 链接。
 * 刻意不引第三方库——渲染逻辑只有几十行，且完全不使用 innerHTML（无 XSS 面）。
 */

// 超过这么多行的代码块默认收起：模型动不动贴一百多行，正文会被淹掉
const FOLD_OVER_LINES = 6;

function CodeBlock({ code, lang }: { code: string; lang: string }) {
  const lines = code ? code.split("\n").length : 0;
  const foldable = lines > FOLD_OVER_LINES;
  // null = 还没手动点过，跟着行数自动决定；点过之后以用户为准
  const [manual, setManual] = useState<boolean | null>(null);
  const collapsed = manual === null ? foldable : !manual;

  if (!foldable) {
    return (
      <pre className="code">
        <code>{code}</code>
        {lang ? <span className="code-lang">{lang}</span> : null}
      </pre>
    );
  }

  return (
    <div className={`code-fold${collapsed ? "" : " open"}`}>
      <button
        className="code-fold-head"
        onClick={() => setManual(collapsed)}
        title={collapsed ? "展开代码" : "收起代码"}
      >
        <span className="code-fold-caret">{collapsed ? "▸" : "▾"}</span>
        <span className="code-fold-title">
          {lang || "代码"} · {lines} 行 · {code.length} 字符
        </span>
        <span className="code-fold-hint">{collapsed ? "展开" : "收起"}</span>
      </button>
      {collapsed ? null : (
        <pre className="code">
          <code>{code}</code>
        </pre>
      )}
    </div>
  );
}

const INLINE_RE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\*[^*\n]+\*)|\[([^\]\n]+)\]\((https?:\/\/[^)\s]+)\)/g;

function renderInline(text: string, keyBase: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let match: RegExpExecArray | null;
  let n = 0;
  INLINE_RE.lastIndex = 0;

  while ((match = INLINE_RE.exec(text)) !== null) {
    if (match.index > last) out.push(text.slice(last, match.index));
    const token = match[0];
    const key = `${keyBase}-i${n++}`;
    if (token.startsWith("`")) {
      out.push(<code key={key}>{token.slice(1, -1)}</code>);
    } else if (token.startsWith("**")) {
      out.push(<strong key={key}>{token.slice(2, -2)}</strong>);
    } else if (token.startsWith("*")) {
      out.push(<em key={key}>{token.slice(1, -1)}</em>);
    } else {
      out.push(
        <a key={key} href={match[5]} target="_blank" rel="noreferrer noopener">
          {match[4]}
        </a>,
      );
    }
    last = match.index + token.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

export function Markdown({ text, streaming }: { text: string; streaming?: boolean }) {
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;
  let key = 0;

  while (i < lines.length) {
    const line = lines[i];

    // 代码块
    if (line.trimStart().startsWith("```")) {
      const lang = line.trim().slice(3).trim();
      const buf: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trimStart().startsWith("```")) {
        buf.push(lines[i]);
        i += 1;
      }
      i += 1;
      blocks.push(<CodeBlock key={`b${key++}`} code={buf.join("\n")} lang={lang} />);
      continue;
    }

    // 空行
    if (line.trim() === "") {
      i += 1;
      continue;
    }

    // 标题
    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    if (heading) {
      const level = heading[1].length;
      const content = renderInline(heading[2], `h${key}`);
      key += 1;
      if (level === 1) blocks.push(<h1 key={`b${key++}`}>{content}</h1>);
      else if (level === 2) blocks.push(<h2 key={`b${key++}`}>{content}</h2>);
      else blocks.push(<h3 key={`b${key++}`}>{content}</h3>);
      i += 1;
      continue;
    }

    // 无序列表
    if (/^\s*[-*+]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*+]\s+/, ""));
        i += 1;
      }
      blocks.push(
        <ul key={`b${key++}`}>
          {items.map((it, idx) => (
            <li key={idx}>{renderInline(it, `li${key}-${idx}`)}</li>
          ))}
        </ul>,
      );
      continue;
    }

    // 有序列表
    if (/^\s*\d+[.)]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+[.)]\s+/, ""));
        i += 1;
      }
      blocks.push(
        <ol key={`b${key++}`}>
          {items.map((it, idx) => (
            <li key={idx}>{renderInline(it, `oli${key}-${idx}`)}</li>
          ))}
        </ol>,
      );
      continue;
    }

    // 引用
    if (/^\s*>\s?/.test(line)) {
      const buf: string[] = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        buf.push(lines[i].replace(/^\s*>\s?/, ""));
        i += 1;
      }
      blocks.push(
        <blockquote key={`b${key++}`}>{renderInline(buf.join(" "), `q${key}`)}</blockquote>,
      );
      continue;
    }

    // 段落
    const para: string[] = [line];
    i += 1;
    while (
      i < lines.length &&
      lines[i].trim() !== "" &&
      !/^\s*(#{1,4}\s|[-*+]\s|\d+[.)]\s|>|```)/.test(lines[i])
    ) {
      para.push(lines[i]);
      i += 1;
    }
    blocks.push(
      <p key={`b${key++}`}>
        {para.map((pl, idx) => (
          <Fragment key={idx}>
            {idx > 0 ? <br /> : null}
            {renderInline(pl, `p${key}-${idx}`)}
          </Fragment>
        ))}
      </p>,
    );
  }

  return (
    <div className="md">
      {blocks}
      {streaming ? <span className="caret" /> : null}
    </div>
  );
}
