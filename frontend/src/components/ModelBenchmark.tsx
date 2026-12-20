import { useState } from "react";
import { ArrowLeft, ArrowRight, Check, Gauge, RefreshCw, Search, Sparkles, Square, Zap } from "lucide-react";
import type { useModelTests } from "../hooks/useModelTests";
import { ms, recommend, speed, stale, type Candidate } from "../lib/models";
import type { ModelCheck } from "../types";
import { Busy } from "./UI";

const LIMIT = 8;

function when(result: ModelCheck) {
  return new Date(result.checked_at * 1000).toLocaleString("zh-CN", {
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

export function Status({ check, active, waiting }: {
  check?: ModelCheck | null; active?: boolean; waiting?: boolean;
}) {
  if (active) return <span className="probe-state measuring"><Busy/>测速中</span>;
  if (waiting) return <span className="probe-state">排队中</span>;
  const expired = check && stale(check);
  const style = !check || expired ? "" : check.ok ? "online" : "failed";
  const label = !check ? "未测" : expired ? "已过期" : check.ok ? "可用" : "失败";
  return <span className={"probe-state " + style}
    title={check ? (check.ok ? when(check) : check.error) : undefined}><i/>{label}</span>;
}

export function CheckDetails({ result }: { result: ModelCheck }) {
  return <div className={"check-info " + (result.ok ? "" : "check-error")} role="status">
    <div className="check-title"><Status check={result}/>
      <strong>{result.ok ? "连接成功" : "连接失败"}</strong>
      <span className="spacer"/><span>{when(result)}</span>
    </div>
    {result.ok ? <>
      <div className="check-values">
        <span>响应延迟<strong>{ms(result.headers_ms)}</strong></span>
        <span>首字延迟<strong>{ms(result.ttft_ms)}</strong></span>
        <span>生成速度<strong>{speed(result)}{result.tps != null && " TPS"}</strong></span>
        <span>总耗时<strong>{ms(result.latency_ms)}</strong></span>
      </div>
      <p>{result.estimated ? "估算输出约 " : "服务商统计输出 "}{result.output_tokens} token
        {!result.streamed ? " · 非流式响应，无法测量首字和 TPS" :
          result.tps == null ? " · 分段数据不足，无法测量 TPS" : result.estimated ? " · ≈ 表示估算速度" : ""}</p>
    </> : <p>{result.error}</p>}
  </div>;
}

interface Props {
  title: string;
  subtitle: string;
  items: Candidate[];
  current?: string;
  queue: ReturnType<typeof useModelTests>["queue"];
  test: (ids: string[]) => void;
  stop: () => void;
  choose: (item: Candidate) => void;
  back: () => void;
  refresh?: () => void;
  refreshing?: boolean;
  error?: string;
}

export default function ModelBenchmark({
  title, subtitle, items, current, queue, test, stop, choose, back, refresh, refreshing, error,
}: Props) {
  const [filter, setFilter] = useState("");
  const [checked, setChecked] = useState<string[]>([]);
  const search = filter.toLowerCase().trim();
  const visible = items.filter(m => (m.label + " " + (m.info || "")).toLowerCase().includes(search));
  const picked = new Set(checked);
  const busy = Boolean(queue || refreshing);
  const first = visible.slice(0, LIMIT).map(m => m.id);
  const best = recommend(items);
  const running = queue?.ids[queue.index];
  const remaining = queue?.ids.slice(queue.index + 1) || [];
  const selected = checked.filter(id => items.some(item => item.id === id));
  const all = first.length > 0 && first.every(id => picked.has(id));

  return <section className="bench" aria-label={title}>
    <div className="bench-title">
      <button type="button" className="icon-button" onClick={back} disabled={busy} aria-label="返回配置"><ArrowLeft/></button>
      <div><h3>{title}</h3><p>{subtitle}</p></div>
      <span className="spacer"/>
      {refresh && <button className="icon-button" title="刷新模型列表" aria-label="刷新模型列表"
        disabled={busy} onClick={refresh}>{refreshing ? <Busy/> : <RefreshCw/>}</button>}
    </div>
    {error && <p role="alert" className="form-error">{error}</p>}
    {best && !queue && <div className="best-model">
      <Sparkles/>
      <div><small>性能推荐 · {best.reason}</small>
        <strong className="clip" title={best.item.label}>{best.item.label}</strong></div>
      <button className="quiet" onClick={() => choose(best.item)} disabled={busy}>使用推荐<ArrowRight/></button>
    </div>}
    <div className="bench-tools">
      <div className="entry"><Search/><input type="search" aria-label="搜索可用模型" placeholder="搜索模型"
        value={filter} onChange={e => setFilter(e.target.value)}/></div>
      <span className="spacer"/>
      {queue ? <>
        <span role="status">{queue.index + 1} / {queue.ids.length}</span>
        <button className="secondary" onClick={stop}><Square/>停止测速</button>
      </> : <>
        {selected.length > 0 && <button className="text-link" onClick={() => setChecked([])}>清空</button>}
        <button className="primary" disabled={busy || (!selected.length && !first.length)}
          onClick={() => test(selected.length ? selected : first)}>
          <Gauge/>{selected.length ? "测速所选" : visible.length > LIMIT ? "测速前 8 项" : "全部测速"}
          {selected.length > 0 ? " (" + selected.length + ")" : visible.length <= LIMIT ? " (" + first.length + ")" : ""}
        </button>
      </>}
    </div>
    <div className="bench-list">
      <div className="bench-row bench-head">
        <input type="checkbox" aria-label="选择前 8 项" checked={all} disabled={busy || !first.length}
          onChange={() => setChecked(all ? [] : first)}/>
        <span>模型名称</span><span>连接</span>
        <span title="从发出请求到收到响应头">延迟</span>
        <span title="从发出请求到第一段可见正文">首字</span>
        <span title="每秒输出的 token 数">TPS</span><span>操作</span>
      </div>
      {!visible.length && <p className="empty-label">{items.length ? "没有匹配的模型" : "没有找到对话模型，可返回配置手动填写模型 ID。"}</p>}
      {visible.map(m => {
        const active = m.id === running;
        const result = m.check?.ok && !active ? m.check : null;
        const isBest = !queue && best?.item.id === m.id;
        return <div key={m.id} className={"bench-entry" + (m.id === current ? " selected" : "")}>
          <div className="bench-row">
            <input type="checkbox" aria-label={"勾选 " + m.label} checked={picked.has(m.id)}
              disabled={busy || (!picked.has(m.id) && selected.length >= LIMIT)}
              onChange={e => setChecked(e.target.checked ? [...selected, m.id] : selected.filter(id => id !== m.id))}/>
            <button className="bench-name" disabled={busy} title={m.label} onClick={() => choose(m)}>
              <span className="clip">{m.label}</span>
              {isBest && <Zap className="best-icon" aria-label="性能推荐"/>}
              {m.id === current && <Check aria-label="已选模型"/>}
              {m.info && <small className="clip">{m.info}</small>}
            </button>
            <Status check={m.check} active={active} waiting={remaining.includes(m.id)}/>
            <span className="bench-number"><small>延迟 </small>{ms(result?.headers_ms)}</span>
            <span className="bench-number"><small>首字 </small>{ms(result?.ttft_ms)}</span>
            <span className="bench-number"><small>TPS </small>{speed(result)}</span>
            <div className="bench-actions">
              <button className="icon-button" disabled={busy} title="测速" aria-label={"测速 " + m.label}
                onClick={() => test([m.id])}><Gauge/></button>
              <button className="text-link" disabled={busy} aria-label={"使用 " + m.label} onClick={() => choose(m)}>使用</button>
            </div>
          </div>
          {m.check && !m.check.ok && !active && <p className="bench-failure">{m.check.error}</p>}
        </div>;
      })}
    </div>
    <div className="bench-note">
      <p>测速会向所选模型各发送一条短消息，可能产生费用。每批最多 8 个，可随时停止。</p>
      <p>延迟计到响应头，首字计到可见正文。TPS 为每秒输出 token 数，≈ 为估算，— 为数据不足。</p>
      <p>推荐优先比较 24 小时内的首字与生成速度，数据不足时按首字或总耗时比较。仅反映速度。</p>
    </div>
  </section>;
}
