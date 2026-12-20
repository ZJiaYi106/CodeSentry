import React from "react";
import ReactMarkdown from "react-markdown";
import type { Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import { displayMath, normalizeMath } from "../lib/math";
import ProjectTree, { hasTreeMarkers } from "./ProjectTree";
import type { TaskOutcome } from "../types";

interface Props {
  summary: string | null;
  outcome?: TaskOutcome;
  error: string | null;
  question?: string | null;
}

const markdownComponents: Components = {
  // Model text is untrusted. Never fetch a remote image automatically.
  img({ alt }) { return <span>{alt || "图片"}</span>; },
  a({ children, href }) {
    if (!href?.startsWith("https://") && !href?.startsWith("http://")) return <span>{children}</span>;
    return <a href={href} rel="noreferrer noopener" target="_blank">{children}</a>;
  },
  pre({ children }) {
    const child = React.Children.toArray(children)[0];
    if (!React.isValidElement<{ children?: React.ReactNode }>(child)) {
      return <pre>{children}</pre>;
    }
    const text = String(child.props.children ?? "").replace(/\n$/, "");
    if (hasTreeMarkers(text)) {
      return <ProjectTree source={text} />;
    }

    return <pre>{children}</pre>;
  },
};

const headings: Record<TaskOutcome, string> = {
  success: "",
  degraded: "离线规则分析",
  partial: "已保留进展",
  failed: "任务未完成",
};

const FinalSummary: React.FC<Props> = ({ summary, outcome, error, question }) => {
  if (!summary && !error) return null;

  return (
    <div className="final-summary">
      {summary && outcome && headings[outcome] && <h3>{headings[outcome]}</h3>}
      {question && <div className="followup-question">追问：{question}</div>}
      {error && (
        <div className="error-banner" role="alert">
          {error}
        </div>
      )}
      {summary && summary !== error && (
        <div className="summary-content markdown-body">
          <ReactMarkdown
            remarkPlugins={[remarkGfm, remarkMath, displayMath]}
            rehypePlugins={[[rehypeKatex, { trust: false, strict: "ignore", maxSize: 20, maxExpand: 500 }]]}
            components={markdownComponents}
          >
            {normalizeMath(summary)}
          </ReactMarkdown>
        </div>
      )}
    </div>
  );
};

export default React.memo(FinalSummary);
