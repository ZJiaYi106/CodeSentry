import { strict as assert } from "node:assert";
import { createRequire } from "node:module";
import test from "node:test";
import { buildSync } from "esbuild";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

// Include the Markdown renderer and the tree component in the same render.
const bundle = buildSync({
  entryPoints: ["src/components/FinalSummary.tsx"],
  bundle: true, platform: "node", format: "cjs", external: ["react"], write: false,
}).outputFiles[0].text;
const mod = { exports: {} };
new Function("require", "module", "exports", bundle)(createRequire(import.meta.url), mod, mod.exports);

function renderReply(summary) {
  return renderToStaticMarkup(React.createElement(mod.exports.default, { summary, error: null }));
}

test("replies typeset single-line display formulas and inline math in Chinese prose", () => {
  const html = renderReply(String.raw`## 1. 黎曼 ζ 函数

最初由欧拉定义在收敛区域：
$$\zeta(s)=\sum_{n=1}^{\infty}\frac{1}{n^{s}},\quad \operatorname{Re}(s)>1$$

它与素数通过欧拉乘积公式紧密相连：
$$\zeta(s)=\prod_{p\ \text{素数}}\frac{1}{1-p^{-s}}$$

除 $s=1$ 处有一个单极点外，函数满足
$$\pi^{-s/2}\Gamma\!\left(\tfrac{s}{2}\right)\zeta(s)=\pi^{-(1-s)/2}\Gamma\!\left(\tfrac{1-s}{2}\right)\zeta(1-s)$$
得到对称性 $s\leftrightarrow 1-s$。`);
  assert.equal(html.match(/class="katex-display"/g)?.length, 3);
  assert.equal(html.match(/class="katex"/g)?.length, 5);
  assert.match(html, /<mfrac>/);
  assert.match(html, /<munderover>/);
  assert.match(html, /素数/);
  assert.doesNotMatch(html, /katex-error|\$\$/);
});

test("supports multiline equations and TeX delimiters alongside Markdown", () => {
  const html = renderReply(String.raw`**行内** \(x_1^2\)，以及 \[a_0\]

\[
\frac{a}{b} + \sqrt{x}
\]

$$
\sum_{i=1}^n i
$$

| 参数 |
| --- |
| $2+2$ |`);
  assert.equal(html.match(/class="katex-display"/g)?.length, 3);
  assert.equal(html.match(/class="katex"/g)?.length, 5);
  assert.match(html, /<strong>行内<\/strong>/);
  assert.match(html, /<table>/);
  assert.doesNotMatch(html, /katex-error/);
});

test("code, prices and escaped dollars remain literal next to formulas", () => {
  const html = renderReply([
    "`$x$` 和 `\\(y\\)`",
    "```js", "const example = '$a$ \\\\[x\\\\] $3 to $5';", "```",
    "```latex", "\\[z^2\\]", "```",
    "价格 $5 到 $20，另付 $12.50。\\$10 和 \\$15。求 $2 + 3$。",
  ].join("\n"));
  assert.match(html, /<code>\$x\$<\/code>/);
  assert.ok(html.includes("<code>\\(y\\)</code>"));
  assert.ok(html.includes("$a$ \\\\[x\\\\] $3 to $5"));
  assert.ok(html.includes("\\[z^2\\]"));
  assert.ok(html.includes("价格 $5 到 $20，另付 $12.50。$10 和 $15。"));
  assert.equal(html.match(/class="katex"/g)?.length, 1);
});

test("numeric expressions and multiline math stay separate from prices and punctuation", () => {
  const html = renderReply(String.raw`月费 $19.99/月，年费 $200/年。计算 $2 x+3$ 和 $1.5$。

再看 \[
x^2 + y^2 = z^2
\]。下文保留。

> $$
> a=b
> $$`);
  assert.ok(html.includes("月费 $19.99/月，年费 $200/年。"));
  assert.ok(html.includes("。下文保留。"));
  assert.equal(html.match(/class="katex-display"/g)?.length, 2);
  assert.equal(html.match(/class="katex"/g)?.length, 4);
  assert.doesNotMatch(html, /katex-error|\$\$/);
});

test("invalid and untrusted TeX cannot break the reply or load remote content", () => {
  const html = renderReply(String.raw`$\frac{1}{$

$\href{https://example.org}{link}$ $\includegraphics{https://example.org/img.png}$

![alt](https://example.org/img.png) 仍能显示 $x$。`);
  assert.match(html, /katex-error/);
  assert.doesNotMatch(html, /<img\b|<a\b/);
  assert.match(html, /仍能显示/);
  assert.match(html, /<mi>x<\/mi>/);
});

function renderTree(tree, error = null) {
  return renderToStaticMarkup(React.createElement(mod.exports.default, {
    summary: ["## Repository structure", "", "```", tree, "```"].join("\n"),
    outcome: error ? "failed" : "degraded",
    error,
  }));
}

test("a rejected task still renders the offline directory tree and the failure", () => {
  const html = renderTree("└── ./\n    ├── calc.py\n    └── README.md", "Approval denied");
  assert.match(html, /任务未完成/);
  assert.match(html, /Approval denied/);
  assert.match(html, /calc\.py/);
  assert.match(html, /README\.md/);
  assert.match(html, /2 项/);
});

test("the first item of a rootless tree is kept", () => {
  const html = renderTree("├── first.py\n└── last.py");
  assert.match(html, /离线规则分析/);
  assert.match(html, /first\.py/);
  assert.match(html, /last\.py/);
  assert.match(html, /2 项/);
});

test("missing ancestors and irregular indentation keep siblings at the same level", () => {
  const html = renderTree("repo/\n│       ├── src/\n│           ├── a.py\n│           └── b.py\n└── docs/");
  for (const name of ["src/", "a.py", "b.py", "docs/"]) assert.ok(html.includes(name));
  assert.match(html, /4 项/);
  assert.ok(!html.includes("repo//"));
});
