import { useEffect, useRef, useState } from "react";
import "katex/dist/katex.min.css";
import { Check, ChevronRight, Copy, Pause, Play, RotateCw, FlaskConical } from "lucide-react";
import { api } from "../lib/api";
import type { TaskDetail, TaskItem } from "../types";
import type { useSSE } from "../hooks/useSSE";
import ApprovalCard from "./ApprovalCard";
import FinalSummary from "./FinalSummary";
import PlanView from "./PlanView";
import ToolCallCard from "./ToolCallCard";
import DiffView from "./DiffView";
import { Busy } from "./UI";
import { ImageStrip, StoredImages } from "./TaskImages";

interface Props {
  pause: () => void;
  resume: () => void;
  submitting: boolean;
  task: string;
  images?: string[];
  imageCount?: number;
  label: string;
  priorId?: string | null;
  tasks: TaskItem[];
  stream: ReturnType<typeof useSSE>;
}

function CopyAnswer({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(false), 1800);
    return () => clearTimeout(timer);
  }, [copied]);
  return <button type="button" className="quiet copy" onClick={async () => {
    try { await navigator.clipboard.writeText(text); setCopied(true); setFailed(false); }
    catch { setFailed(true); }
  }}>{copied ? <Check/> : <Copy/>}{failed ? "请手动复制" : copied ? "已复制" : "复制回复"}</button>;
}

function Earlier({ id, tasks }: { id: string; tasks: TaskItem[] }) {
  const [turns, setTurns] = useState<TaskDetail[]>([]);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [partial, setPartial] = useState(false);
  const index = new Map(tasks.map(t => [t.task_id, t]));
  const ids: string[] = [];
  let parent: string | null = id;
  while (parent && ids.length < 12 && !ids.includes(parent)) {
    ids.unshift(parent);
    parent = index.get(parent)?.followup_of ?? null;
  }
  const path = ids.join(",");
  useEffect(() => {
    const controller = new AbortController();
    setPartial(false);
    const previous = path.split(",");
    void Promise.allSettled(previous.map(item => api<TaskDetail>("/tasks/" + item, "GET", undefined, controller.signal)))
      .then(values => {
        if (controller.signal.aborted) return;
        setTurns(values.flatMap(r => r.status === "fulfilled" ? [r.value] : []));
        setPartial(values.some(r => r.status === "rejected"));
      });
    return () => controller.abort();
  }, [path]);
  return <div>
    {partial && <p className="empty-label">部分历史任务已过期或暂时无法获取。</p>}
    {turns.map(t => <details className="earlier" key={t.task_id} onToggle={e => {
      const open = e.currentTarget.open;
      setExpanded(prev => ({ ...prev, [t.task_id]: open }));
    }}>
      <summary><ChevronRight/><span className="clip">{t.task}</span><small>{t.model_label}</small></summary>
      {!!t.image_count && expanded[t.task_id] && <StoredImages taskId={t.task_id}/>}
      <FinalSummary summary={t.final_summary} error={t.error} outcome={t.outcome}/>
    </details>)}
  </div>;
}

export default function Conversation({ task, images, imageCount, label, priorId, tasks, stream, pause, resume, submitting }: Props) {
  const { running, approvals, taskId, error, events, connected, summary, outcome, toolCalls } = stream;
  const scroll = useRef<HTMLDivElement>(null);
  const approval = useRef<HTMLDivElement>(null);
  const pending = approvals.find(a => a.status === "pending");
  useEffect(() => {
    if (scroll.current) scroll.current.scrollTop = 0;
  }, [taskId]);
  useEffect(() => {
    if (pending && approval.current) approval.current.scrollIntoView({ block: "nearest" });
  }, [pending?.id]);
  const recent = events[events.length - 1];
  const { goal, paused } = stream;
  const verdict = goal?.verification;
  const goalText = paused ? "已暂停" : verdict === "blocked" ? "测试环境受阻" :
    verdict === "passed" ? "必要检查已通过" : verdict === "failed" ? "测试未通过" :
    running ? "目标验收" : outcome === "degraded" ? "未生成候选" : "尚未验证";
  const latest = new Map<string, number>();
  toolCalls.forEach((call, i) => {
    if (call.tool === "write_patch" && call.success) latest.set(String(call.data?.target_file || call.data?.file), i);
  });
  return <div className="conversation" ref={scroll}>
    <div className="reading">
      {priorId && <Earlier key={priorId} id={priorId} tasks={tasks}/>}
      {task && <div className="question">
        {images ? <ImageStrip urls={images}/> : !!imageCount && taskId && <StoredImages key={taskId} taskId={taskId}/>}
        {task}
      </div>}
      <div className="assistant">
        <img src="/codesentry.svg" width="24" height="24" alt=""/>
        <strong>CodeSentry</strong><span className="tag clip">{label}</span>
        {running && connected && taskId && <button className="quiet pause" onClick={pause} disabled={submitting}><Pause/>暂停</button>}
      </div>
      {(events.length > 0 || running) && <details className="activity">
        <summary>
          {running ? <Busy/> : <ChevronRight/>}
          <span className="clip">{running ? (pending ? "等待审批" : recent?.content || "正在连接…") : "执行过程"}</span>
          {events.length > 0 && <small>{events.length} 条记录</small>}
        </summary>
        <ol>{events.map(event => <li key={event.id}><strong>{event.agent}</strong>{event.content}</li>)}</ol>
        {!running && <PlanView plan={stream.plan}/>}
        {!pending && <ApprovalCard approvals={approvals} disabled onResolve={() => undefined}/>}
        <ToolCallCard calls={toolCalls}/>
      </details>}
      {goal && (goal.required.length > 0 || goal.attempts > 0) && <div className={"goal-progress " + verdict}>
        <div><FlaskConical/><strong>{goalText}</strong>
          {goal.attempts > 0 && <small>第 {goal.attempts} 轮</small>}
          {running && <small>剩余 {goal.remaining} 次模型调用</small>}
        </div>
        {goal.required.map(cmd => <code key={cmd}>{cmd}</code>)}
        {verdict === "blocked" && <p>已保留当前版本。检查 Docker、测试镜像和项目依赖后可继续。</p>}
      </div>}
      {running && <PlanView plan={stream.plan}/>}
      {pending && <div ref={approval}>
        <ApprovalCard approvals={approvals} disabled={!connected}
          onResolve={(id, action) => { if (taskId) void stream.resolveApproval(taskId, id, action); }}/>
      </div>}
      <FinalSummary {...{ summary, error, outcome }}/>
      {!running && !stream.canReconnect && taskId && (paused || error) &&
        <button className="secondary reconnect" onClick={resume} disabled={submitting}>
          <Play/>{paused ? "继续任务" : "从上次进度继续"}
        </button>}
      {stream.canReconnect && <button className="secondary reconnect" onClick={stream.reconnect}><RotateCw/>重新连接当前任务</button>}
      {toolCalls.map((call, i) => call.tool === "write_patch" && latest.get(String(call.data?.target_file || call.data?.file)) === i && typeof call.data?.diff === "string" ?
        <DiffView key={i} diff={call.data.diff} fileName={String(call.data.file || "")}/> : null)}
      {!running && summary && <CopyAnswer key={taskId} text={summary}/>}
    </div>
  </div>;
}
