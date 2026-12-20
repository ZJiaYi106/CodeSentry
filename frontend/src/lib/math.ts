import type { Root } from "mdast";
import { fromMarkdown } from "mdast-util-from-markdown";
import { visit } from "unist-util-visit";

// A price can otherwise consume the opening $ of the next expression.
// Keep numeric formulas like $2 x + 3$ and $1.5$ intact.
function looksLikePrice(text: string, offset: number) {
  const next = text.indexOf("$", offset + 1);
  if (next === -1) return false;
  return /\d/.test(text.charAt(next + 1)) || /\s/.test(text[next - 1])
    || /^\d+(?:,\d{3})*(?:\.\d+)?(?:[，。！？、；：元块]|[.,;!?](?!\d))/.test(text.slice(offset + 1, next));
}

function normalizeText(text: string) {
  // Match escaped backslashes and dollars first so they stay literal.
  const delimiters = /\\\\|\\\$|\\\((.+?)\\\)|\\\[([\s\S]+?)\\\]|\$\$([\s\S]+?)\$\$|\$(?=\d)/g;
  return text.replace(delimiters, (match, inline, bracket, dollars, offset) => {
    if (inline) return "$" + inline + "$";
    const display = bracket ?? dollars;
    if (display) {
      if (!display.includes("\n")) return "$$" + display + "$$";
      // A multiline fence must be on its own line, even before punctuation.
      const before = text.slice(text.lastIndexOf("\n", offset - 1) + 1, offset);
      const after = text.slice(offset + match.length);
      const open = /^[ \t>]*$/.test(before) ? "$$" : "\n$$";
      const close = /^[ \t]*(?:\r?\n|$)/.test(after) ? "$$" : "$$\n";
      const start = /^[ \t]*\r?\n/.test(display) ? open : open + "\n";
      const end = /\n[ \t>]*$/.test(display) ? close : "\n" + close;
      return start + display + end;
    }
    return match === "$" && looksLikePrice(text, offset) ? "\\$" : match;
  });
}

// Markdown consumes the backslashes in \(...\) and \[...\] during parsing.
// Normalize them before remark-math runs, without modifying literal code.
export function normalizeMath(source: string) {
  if (!/\\[(\[]|\$[\d$]/.test(source)) return source;
  if (!/[`~<\[]|^(?: {4}|\t)/m.test(source)) return normalizeText(source);
  let result = "";
  let offset = 0;
  visit(fromMarkdown(source), ["inlineCode", "code", "html", "definition", "link", "image"], node => {
    const start = node.position?.start.offset;
    const end = node.position?.end.offset;
    if (start === undefined || end === undefined || start < offset) return;
    result += normalizeText(source.slice(offset, start)) + source.slice(start, end);
    offset = end;
  });
  return result + normalizeText(source.slice(offset));
}

// remark-math parses single-line $$...$$ as inline math. Use display style
// for these too, so sums, products and fractions get full-size limits.
export function displayMath() {
  return (tree: Root, file: { value: unknown }) => {
    const source = String(file.value);
    visit(tree, "inlineMath", node => {
      const offset = node.position?.start.offset;
      if (offset !== undefined && source.startsWith("$$", offset) && node.data) {
        node.data.hProperties = { className: ["language-math", "math-display"] };
      }
    });
  };
}
