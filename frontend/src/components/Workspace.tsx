import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import {
  Bug, ChevronDown, ChevronRight, CodeXml, FileSearch, Files, Folder, FolderInput,
  PanelLeftOpen, Plus, Settings2, TestTubeDiagonal, X,
} from "lucide-react";
import { codingStats } from "../lib/models";
import { useSSE } from "../hooks/useSSE";
import { api, errorText } from "../lib/api";
import type { Account, Effort, Mode, ModelCatalog, Project, TaskItem } from "../types";
import { Busy, ThemeButton } from "./UI";
import Sidebar from "./Sidebar";
import TaskInput from "./TaskInput";
import { useTaskImages } from "./TaskImages";
import Models from "./Models";
import { CreateProject, ProjectFiles } from "./Projects";

const Conversation = lazy(() => import("./Conversation"));

const prompts = [
  { icon: FileSearch, name: "分析项目", text: "分析项目结构，说明核心模块的职责和主要调用关系。", mode: "ask" },
  { icon: CodeXml, name: "审查代码", text: "审查项目代码，按影响范围列出问题和改进建议。", mode: "ask" },
  { icon: Bug, name: "修复问题", text: "请定位并修复以下问题：", mode: "agent" },
  { icon: TestTubeDiagonal, name: "编写测试", text: "为核心功能编写测试，覆盖边界条件和异常处理。", mode: "agent" },
] as const;

interface Props {
  user: Account;
  dark: boolean;
  toggle: () => void;
  onExit: () => void;
}

export default function Workspace({ user, dark, toggle, onExit }: Props) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState("");
  const [tasks, setTasks] = useState<TaskItem[]>([]);
  const [catalog, setCatalog] = useState<ModelCatalog>();
  const [model, selectModel] = useState("");
  const [override, setEffort] = useState<Effort>();
  const setModel = (id: string) => { selectModel(id); setEffort(undefined); };
  const [mode, setMode] = useState<Mode>("agent");
  const [checks, setChecks] = useState("");
  const [runner, setRunner] = useState<{ready: boolean; message: string}>();
  const [draft, setDraft] = useState("");
  const images = useTaskImages();
  const [turn, setTurn] = useState<{
    task: string; label: string; parent?: string | null; images?: string[]; imageCount?: number;
  }>();
  const [dialog, setDialog] = useState<"project" | "models" | null>(null);
  const [fileOpen, setFileOpen] = useState(false);
  const [files, setFiles] = useState<string[]>([]);
  const [refreshFiles, setRefreshFiles] = useState(0);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [sidebar, setSidebar] = useState(() => window.innerWidth > 820);
  const editor = useRef<HTMLTextAreaElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const stream = useSSE();
  const { taskId, running, reset } = stream;
  const project = projects.find(p => p.id === projectId);
  const selected = catalog?.models.find(m => m.id === model);
  const effort = override ?? selected?.reasoning_effort ?? "auto";
  const active = !!turn || !!stream.error || running;
  const hasOtherRuns = tasks.some(t => t.status === "running" && t.task_id !== taskId);

  useEffect(() => {
    const ctrl = new AbortController();
    const fetchList = <T,>(path: string) => api<T>(path, "GET", undefined, ctrl.signal);
    void Promise.all([fetchList<Project[]>("/projects"), fetchList<ModelCatalog>("/models"), fetchList<TaskItem[]>("/tasks")])
      .then(([list, models, items]) => {
        if (ctrl.signal.aborted) return;
        setProjects(list); setCatalog(models); setTasks(items);
        setProjectId(items[0]?.project_id || list[list.length - 1]!.id);
        setModel(models.default_id || "");
      }).catch(err => { if (!ctrl.signal.aborted) setError(errorText(err)); });
    return () => ctrl.abort();
  }, [retry]);

  useEffect(() => {
    if (!projectId) return;
    const ctrl = new AbortController();
    api<string[]>("/projects/" + projectId + "/files", "GET", undefined, ctrl.signal)
      .then(list => { if (!ctrl.signal.aborted) setFiles(list); })
      .catch(err => { if (!ctrl.signal.aborted) setError(errorText(err)); });
    return () => ctrl.abort();
  }, [projectId, refreshFiles, running]);

  useEffect(() => {
    if (!projectId) return;
    const ctrl = new AbortController();
    const reload = async () => {
      try {
        const items = await api<TaskItem[]>("/tasks", "GET", undefined, ctrl.signal);
        if (!ctrl.signal.aborted) setTasks(items);
      } catch (err) { if (!ctrl.signal.aborted) setError(errorText(err)); }
    };
    void reload();
    const poll = hasOtherRuns ? window.setInterval(reload, 5000) : undefined;
    return () => { ctrl.abort(); window.clearInterval(poll); };
  }, [projectId, taskId, running, hasOtherRuns]);

  useEffect(() => {
    const ctrl = new AbortController();
    const refresh = () => {
      api<{ ready: boolean; message: string }>("/runner", "GET", undefined, ctrl.signal)
        .then(state => { if (!ctrl.signal.aborted) setRunner(state); })
        .catch(() => { if (!ctrl.signal.aborted) setRunner({ready:false, message:"未能检查隔离测试环境"}); });
    };
    refresh();
    window.addEventListener("focus", refresh);
    return () => {ctrl.abort();window.removeEventListener("focus", refresh);};
  }, [projectId]);

  const toNew = useCallback((next?: string) => {
    images.clear();
    if (next && next !== projectId) { setProjectId(next); setFiles([]); setFileOpen(false); }
    setChecks(""); reset(); setTurn(undefined); setDraft(""); setError(""); setMode("agent"); setEffort(undefined);
    if (window.innerWidth <= 820) setSidebar(false);
    requestAnimationFrame(() => editor.current?.focus());
  }, [projectId, reset]);

  useEffect(() => {
    const media = window.matchMedia("(max-width: 820px)");
    const resized = () => setSidebar(!media.matches);
    const shortcuts = (e: KeyboardEvent) => {
      if (dialog) return;
      if (e.key === "Escape") {
        setFileOpen(false);
        if (media.matches) setSidebar(false);
      }
      if (e.altKey && e.code === "KeyN" && !submitting) { e.preventDefault(); toNew(); }
      if ((e.metaKey || e.ctrlKey) && e.code === "KeyK") {
        e.preventDefault(); setSidebar(true); requestAnimationFrame(() => searchRef.current?.focus());
      }
    };
    media.addEventListener("change", resized);
    window.addEventListener("keydown", shortcuts);
    return () => { media.removeEventListener("change", resized); window.removeEventListener("keydown", shortcuts); };
  }, [dialog, submitting, toNew]);

  const manage = () => { setDialog("models"); if (window.innerWidth <= 820) setSidebar(false); };
  const create = () => { setDialog("project"); if (window.innerWidth <= 820) setSidebar(false); };
  const logout = async () => {
    try { await api("/auth/logout", "POST"); onExit(); }
    catch (err) { setError(errorText(err)); }
  };
  const openTask = (item: TaskItem) => {
    if (item.project_id !== projectId) { setFiles([]); setFileOpen(false); setProjectId(item.project_id); }
    images.clear();
    setTurn({ task: item.task, parent: item.followup_of, label: item.model_label, imageCount: item.image_count });
    setMode(item.mode); setChecks((item.checks ?? []).join("\n")); setDraft(""); setError("");
    setModel(catalog?.models.find(m => m.id === item.model_id)?.id || "");
    setEffort(item.reasoning_effort);
    if (window.innerWidth <= 820) setSidebar(false);
    void stream.openTask(item.task_id);
  };
  const send = async () => {
    if (!project || submitting || running || images.pending) return;
    const attachments = images.urls.length ? images.urls : undefined;
    if (attachments ? !selected : !draft.trim()) return;
    setError(""); setSubmitting(true);
    const question = draft.trim() || "请分析所附图片。";
    setTurn({ task: question, label: selected?.label || "离线模式", parent: taskId, images: attachments });
    try {
      const id = await stream.startTask(question, undefined, taskId || undefined,
        { mode, images: attachments, checks: mode === "ask" ? [] : checks.split(/\r?\n/).map(x => x.trim()).filter(Boolean),
          project_id: project.id, model_id: selected?.id || "", reasoning_effort: selected ? effort : undefined });
      if (id) {
        images.clear();
        setDraft(prev => prev === draft ? "" : prev);
      }
    } finally { setSubmitting(false); }
  };
  const pause = async () => {
    if (!taskId || !running) return;
    try { await api("/tasks/" + taskId + "/pause", "POST"); }
    catch (err) { setError(errorText(err)); }
  };
  const resume = async () => {
    if (!taskId || submitting || running) return;
    setSubmitting(true); setError("");
    try {
      openTask(await api<TaskItem>("/tasks/" + taskId + "/resume", "POST"));
    } catch (err) { setError(errorText(err)); }
    finally { setSubmitting(false); }
  };
  const cancel = async () => {
    if (!taskId) return;
    try { await api("/tasks/" + taskId + "/cancel", "POST"); }
    catch (err) { setError(errorText(err)); }
  };

  if (!catalog || !project) return <div className="boot">
    {error ? <><p>{error}</p>
      <button className="secondary" onClick={() => {setRetry(retry + 1);setError("");}}>重新加载</button>
      <button className="quiet" onClick={logout}>退出登录</button></> : <Busy/>}
  </div>;

  return <div className={"workbench" + (sidebar ? " show-nav" : "") + (fileOpen ? " show-files" : "")}>
    {sidebar && <>
      <button className="scrim" onClick={() => setSidebar(false)} aria-label="收起导航"/>
      <Sidebar {...{projects, tasks, taskId, user, searchRef, create, manage, logout, submitting}}
        selected={projectId} onNew={toNew} onTask={openTask} toggle={() => setSidebar(false)} />
    </>}
    <main className="workspace">
      <header className="bar">
        {!sidebar && <>
          <button className="icon-button" onClick={() => setSidebar(true)} title="展开侧栏" aria-label="展开侧栏"><PanelLeftOpen/></button>
          <button className="icon-button" onClick={() => toNew()} title="新建任务" aria-label="新建任务" disabled={submitting}><Plus/></button>
        </>}
        <div className="crumb"><Folder/><span className="clip" title={project.name}>{project.name}</span><ChevronDown/>
          <select value={projectId} onChange={e => e.target.value ? toNew(e.target.value) : create()} aria-label="切换项目" disabled={submitting}>
            {projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
            <option value="">＋ 新建项目</option>
          </select>
        </div>
        <ChevronRight className="crumb-arrow"/>
        <span className="bar-title clip">{turn?.task || "新建任务"}</span>
        <span className="spacer"/>
        <ThemeButton dark={dark} toggle={toggle}/>
        <button className="icon-button" onClick={manage} title="管理模型" aria-label="管理模型"><Settings2/></button>
        <button className="icon-button" onClick={() => setFileOpen(!fileOpen)} aria-pressed={fileOpen} title="项目文件" aria-label="项目文件"><Files/></button>
      </header>
      {error && <div className="workspace-error" role="alert">{error}
        <button className="icon-button" onClick={() => setError("")} aria-label="关闭提示"><X/></button></div>}
      <section className={active ? "task-page" : "welcome"}>
        {active && <Suspense fallback={<div className="conversation"><Busy label="正在加载对话"/></div>}>
          <Conversation {...{ tasks, stream, pause, resume, submitting }} task={turn?.task || ""}
            images={turn?.images} imageCount={turn?.imageCount} priorId={turn?.parent} label={turn?.label || "离线模式"}/>
        </Suspense>}
        <div className="composer-area">
          {!active && <div className="greeting">
            <img width="48" height="48" src="/codesentry.svg" alt=""/>
            <h1>今天想做点什么？</h1>
            <button className="quiet" onClick={create}><FolderInput/>导入本地项目</button>
          </div>}
          <TaskInput images={images} stats={codingStats(catalog.models, tasks, project.id, mode)} {...{checks, setChecks, draft, setDraft, editor, model, setModel, effort, setEffort, catalog, mode, setMode, manage, send,
            files, cancel, running, active, submitting}} createProject={create} openFiles={() => setFileOpen(true)} />
          {!active && <div className="prompts">
            {prompts.map(p => <button key={p.name} onClick={() => {setMode(p.mode); setDraft(p.text); editor.current?.focus();}}>
              <p.icon/>{p.name}
            </button>)}
          </div>}
          <div className="composer-note">
            {mode !== "ask" && runner && <span className={"runner " + (runner.ready ? "ready" : "")}
              title={runner.message}>{runner.ready ? "隔离测试就绪" : runner.message}</span>}
            {!selected ? <>离线模式仅支持规则分析 <button className="text-link" onClick={manage}>配置模型</button></>
              : <><span>Enter 发送</span>{mode !== "ask" && <span>点 + 添加验收命令</span>}</>}
          </div>
        </div>
      </section>
    </main>
    {fileOpen && <ProjectFiles {...{project, files, create}} key={projectId} close={() => setFileOpen(false)}
      refresh={() => setRefreshFiles(n => n + 1)}
      insert={file => { setDraft(value => (value && !value.endsWith(" ") ? value + " " : value) + "@" + file + " ");
        setFileOpen(false); editor.current?.focus(); }} />}
    {dialog === "models" && <Models catalog={catalog} current={model} close={() => setDialog(null)}
      onUse={setModel}
      onCheck={(id, check) => setCatalog(prev => prev && ({
        ...prev, models: prev.models.map(m => m.id === id ? { ...m, last_test: check } : m),
      }))}
      refresh={async id => {
        const next = await api<ModelCatalog>("/models");
        setCatalog(next);
        setModel(id ?? (next.models.some(m => m.id === model) ? model : next.default_id || ""));
      }}/>}
    {dialog === "project" && <CreateProject close={() => setDialog(null)} onCreated={item => {
      setProjects(items => [...items, item]); setDialog(null); toNew(item.id);
    }} />}
  </div>;
}
