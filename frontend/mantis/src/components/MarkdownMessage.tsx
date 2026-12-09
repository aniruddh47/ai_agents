import { useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

export function MarkdownMessage({ content, onApplyCode, onInsertCode }: { content: string; onApplyCode?: (code: string) => void; onInsertCode?: (code: string) => void }) {
  const [copied, setCopied] = useState(false);
  return <div className="markdown-message"><ReactMarkdown remarkPlugins={[remarkGfm]} components={{
    a: ({ href, children }) => <a href={href} target="_blank" rel="noreferrer">{children}</a>,
    code: ({ className, children, ...props }) => {
      const inline = !className?.includes("language-");
      const code = String(children).replace(/\n$/, "");
      if (inline) return <code className={className} {...props}>{children}</code>;
      const language = className?.replace("language-", "") || "code";
      const copy = async () => { await navigator.clipboard?.writeText(code); setCopied(true); window.setTimeout(() => setCopied(false), 1200); };
      return <div className="markdown-code-card"><div className="markdown-code-header"><span>{language}</span><span><button onClick={() => void copy()}>{copied ? "Copied" : "Copy"}</button>{onApplyCode && <button onClick={() => onApplyCode(code)}>Apply</button>}{onInsertCode && <button onClick={() => onInsertCode(code)}>Insert</button>}</span></div><pre><code>{code}</code></pre></div>;
    },
  }}>{content}</ReactMarkdown></div>;
}
