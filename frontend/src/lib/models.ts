import type { Effort, Mode, ModelCheck, ModelProfile, Provider, TaskItem } from "../types";

// The API always receives the displayed destination. Never change an existing
// unversioned endpoint on edit or infer a new path during an authenticated retry.
export function modelEndpoint(input: string, provider: Provider, previous?: ModelProfile, autoVersion = true) {
  const base = input.trim().replace(/\/+$/, "");
  const unchanged = previous?.provider === provider && previous.base_url === base;
  const canVersion = provider === "openai" && !unchanged && /^https:\/\/[^\s/?#@\\]+$/i.test(base);
  const url = canVersion && autoVersion ? base + "/v1" : base;
  const sameEndpoint = previous?.provider === provider && previous.base_url === url;
  return { url, canVersion, sameEndpoint };
}

export const strengths: { id: Effort; label: string; description: string }[] = [
  { id: "auto", label: "自动", description: "跟随模型默认设置" },
  { id: "low", label: "低", description: "适合快速问答" },
  { id: "medium", label: "中", description: "兼顾速度与分析深度" },
  { id: "high", label: "高", description: "适合复杂任务，可能更慢、消耗更多 token" },
];

export function effortLabel(effort: Effort) {
  return strengths.find(item => item.id === effort)?.label || "自动";
}

export function ms(value?: number | null): string {
  if (value == null) return "—";
  return value < 1000 ? value + " ms" : (value / 1000).toFixed(2) + " s";
}

export function speed(check?: ModelCheck | null): string {
  return check?.ok && check.tps != null
    ? (check.estimated ? "≈" : "") + check.tps.toFixed(1) : "—";
}

export function stale(check: ModelCheck, now = Date.now()) {
  return now - check.checked_at * 1000 > 86_400_000;
}

export function checkSummary(check?: ModelCheck | null) {
  if (!check) return "未测速";
  if (stale(check)) return "结果已过期";
  if (!check.ok) return "连接失败";
  if (check.ttft_ms == null) return "总计 " + ms(check.latency_ms);
  return "首字 " + ms(check.ttft_ms) + (check.tps ? " · " + speed(check) + " TPS" : "");
}

export interface Candidate {
  id: string;
  label: string;
  info?: string;
  check?: ModelCheck | null;
}

export function savedModels(models: ModelProfile[]): Candidate[] {
  return models.map(m => ({
    id: m.id, label: m.label, info: m.model + " · 思考 " + effortLabel(m.reasoning_effort), check: m.last_test,
  }));
}

// Rank like-for-like samples only. If no decode rate can be measured, prefer
// first text, then total time. A fast error or a stale result can never win.
export function recommend(items: Candidate[], now = Date.now()) {
  let best: { item: Candidate; tier: number; time: number; reason: string } | undefined;
  for (const item of items) {
    const result = item.check;
    if (!result?.ok || stale(result, now)) continue;
    const first = result.ttft_ms;
    const full = first != null && result.tps != null && result.tps > 0;
    const tier = full ? 0 : first != null ? 1 : 2;
    const time = full ? first + 99000 / result.tps! : first ?? result.latency_ms;
    const reason = full ? "预计 100 token 用时 " + ms(Math.round(time))
      : (tier === 1 ? "按首字延迟 " : "按总耗时 ") + ms(time);
    if (!best || tier < best.tier || (tier === best.tier && time < best.time)) {
      best = { item, tier, time, reason };
    }
  }
  return best;
}

// Never mix a speed probe with evidence from real project checks.
export function codingStats(models: ModelProfile[], tasks: TaskItem[], project: string, mode: Mode) {
  const rows = models.map(m => {
    const trials = tasks.filter(t => t.project_id === project && t.mode === mode &&
      t.model_id === m.id && m.revision && t.model_revision === m.revision &&
      t.reasoning_effort === m.reasoning_effort && t.status !== "paused" && t.status !== "running" &&
      (t.verification === "failed" || (t.verification === "passed" && t.outcome === "success")));
    const passed = trials.filter(t => t.verification === "passed");
    return { id: m.id, count: trials.length, passed: passed.length, rate: passed.length / (trials.length || 1),
      repaired: passed.filter(t => (t.attempts ?? 0) > 1).length };
  });
  const ranked = rows.filter(r => r.count >= 3).sort((a, b) => b.rate - a.rate);
  return {
    byId: new Map(rows.map(r => [r.id, r])),
    best: ranked.length > 1 && ranked[0].rate > ranked[1].rate ? ranked[0].id : undefined,
  };
}
