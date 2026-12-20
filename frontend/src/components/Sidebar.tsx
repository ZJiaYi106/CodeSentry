import { useState, type RefObject } from "react";
import {
  Check, ChevronDown, Folder, FolderOpen, FolderPlus, LogOut, MessageSquare,
  PanelLeftClose, Plus, Search, Settings2, X,
} from "lucide-react";
import type { Account, Project, TaskItem } from "../types";
import { Brand } from "./UI";

interface Props {
  user: Account; projects: Project[]; selected: string; tasks: TaskItem[]; taskId: string | null;
  onTask: (item: TaskItem) => void; onNew: (project?: string) => void;
  toggle: () => void; create: () => void; manage: () => void; logout: () => void;
  searchRef: RefObject<HTMLInputElement>; submitting: boolean;
}

function date(value: string) {
  const time = new Date(value);
  if (time.toDateString() === new Date().toDateString())
    return time.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
  return (time.getMonth() + 1) + "/" + time.getDate();
}

export default function Sidebar(props: Props) {
  const [query, setQuery] = useState("");
  const [hidden, setHidden] = useState(false);
  const [allProjects, setAllProjects] = useState(false);
  const { tasks, taskId, user, selected, projects, submitting } = props;
  const term = query.trim().toLocaleLowerCase();
  const parents = new Set(tasks.map(t => t.followup_of));
  const list = tasks.filter(item => {
    if (term) return item.task.toLowerCase().includes(term);
    return (item.task_id === taskId || !parents.has(item.task_id)) && item.project_id === selected;
  });
  return <aside className="sidebar" aria-label="任务导航">
    <div className="sidebar-top"><Brand/>
      <button className="icon-button" onClick={props.toggle} title="收起侧栏" aria-label="收起侧栏"><PanelLeftClose/></button>
    </div>
    <div className="side-actions">
      <button className="new-task" disabled={submitting} onClick={() => {setQuery(""); props.onNew();}}>
        <Plus/>新建任务<kbd>Alt N</kbd>
      </button>
      <div className="side-find">
        <Search/><input ref={props.searchRef} placeholder="搜索任务" value={query} onChange={e => setQuery(e.target.value)} aria-label="搜索任务" />
        {query ? <button className="icon-button" aria-label="清除搜索" onClick={() => setQuery("")}><X/></button>
          : <kbd>{/Mac/.test(navigator.platform) ? "⌘ K" : "Ctrl K"}</kbd>}
      </div>
    </div>
    <div className="side-scroll">
      {!term && <section className="project-nav">
        <div className="side-label"><button onClick={() => setHidden(!hidden)} aria-expanded={!hidden}>
          项目<ChevronDown className={hidden ? "rotate" : ""}/></button>
          <button className="icon-button" aria-label="新建项目" title="新建项目" onClick={props.create}><FolderPlus/></button>
        </div>
        {!hidden && <>
          {projects.filter((p, i) => allProjects || i < 5 || p.id === selected).map(p =>
            <button key={p.id} className={"side-row " + (selected === p.id ? "selected" : "")} title={p.name}
              disabled={submitting} onClick={() => {props.onNew(p.id); setQuery("");}} >
              {selected === p.id ? <FolderOpen/> : <Folder/>}<span className="clip">{p.name}</span>
              {selected === p.id && <Check/>}
            </button>)}
          {projects.length > 5 && <button className="more-projects" onClick={() => setAllProjects(!allProjects)}>
            {allProjects ? "收起" : "查看全部项目"}</button>}
        </>}
      </section>}
      <section>
        <div className="side-label">{term ? "搜索结果 · 所有项目" : "最近任务"}</div>
        {list.map(item => <button key={item.task_id} disabled={submitting} title={item.task}
          className={"side-row recent " + (item.task_id === taskId ? "active" : "")} onClick={() => { setQuery(""); props.onTask(item); }}>
          {item.status === "running" ? <i className="live-dot"/> : <MessageSquare/>}
          <span className="clip">{item.task}</span><time>{item.status === "paused" ? "已暂停" : date(item.created_at)}</time>
        </button>)}
        {!list.length && <p className="empty-label">{term ? "未找到匹配的任务" : "暂无任务记录"}</p>}
      </section>
    </div>
    <div className="side-foot">
      <button className="side-row" onClick={props.manage}><Settings2/>模型设置</button>
      <div className="user-row">
        <span className="avatar">{user.username.slice(0,1).toUpperCase()}</span>
        <strong className="clip" title={user.username}>{user.username}</strong>
        <button className="icon-button" aria-label="退出登录" title="退出登录" onClick={props.logout}><LogOut/></button>
      </div>
    </div>
  </aside>;
}
