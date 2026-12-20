import { useEffect, useRef, useState } from "react";
import {
  ArrowLeft, AtSign, ChevronRight, Download, FileCode2, FilePlus2, FolderInput,
  FolderOpen, FolderPlus, RefreshCw, Search, X,
} from "lucide-react";
import { api, errorText } from "../lib/api";
import { readSources, type SourceFile } from "../lib/projects";
import type { Project } from "../types";
import { Busy, Dialog } from "./UI";

export function CreateProject({ close, onCreated }: {
  close: () => void; onCreated: (project: Project) => void;
}) {
  const [name, setName] = useState("");
  const [files, setFiles] = useState<SourceFile[]>([]);
  const [skipped, setSkipped] = useState(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const single = useRef<HTMLInputElement>(null);
  const folder = useRef<HTMLInputElement | null>(null);
  async function pick(input: HTMLInputElement) {
    const contents = Array.from(input.files || []);
    if (!contents.length) return;
    input.value = "";
    setBusy(true); setError(""); setFiles([]); setSkipped(0);
    try {
      const result = await readSources(contents);
      setFiles(result.sources); setSkipped(result.skipped);
      setName(result.root || name.trim() || contents[0].name.split(".")[0]);
    } catch (err) { setError(errorText(err)); }
    finally { setBusy(false); }
  }
  async function submit() {
    if (!name.trim() || busy) return;
    setBusy(true); setError("");
    try {
      const project = await api<Project>("/projects", "POST", { name: name.trim(), files });
      onCreated(project);
    } catch (err) { setError(errorText(err)); }
    finally { setBusy(false); }
  }
  return <Dialog onClose={close} title="新建项目" busy={busy}>
    <form onSubmit={e => { e.preventDefault(); void submit(); }}>
      <div className="form-body">
        <input type="file" multiple hidden ref={el => { folder.current = el; el?.setAttribute("webkitdirectory", ""); }}
          onChange={e => void pick(e.target)} aria-label="选择项目文件夹"/>
        <input type="file" multiple hidden ref={single} onChange={e => void pick(e.target)} aria-label="选择项目文件"/>
        <fieldset disabled={busy}>
          <div className="source-options">
            <button type="button" onClick={() => folder.current?.click()}><FolderInput/>选择文件夹</button>
            <button type="button" onClick={() => single.current?.click()}><FilePlus2/>选择文件</button>
          </div>
          <p className="field-note">导入文件副本，原目录不会改动。仅接收 UTF-8 文本，自动跳过隐藏项、依赖目录和大于 1 MB 的文件。</p>
          {files.length > 0 && <div className="import-list">
            <div className="row"><strong>已选 {files.length} 个文件</strong>{skipped > 0 && <span>跳过 {skipped} 项</span>}</div>
            <ul>{files.map((file, i) => <li key={i}><FileCode2/><span className="clip">{file.path}</span>
              <button className="icon-button" type="button" aria-label={"移除 " + file.path} onClick={() => setFiles(files.filter((_, j) => j !== i))}><X/></button>
            </li>)}</ul>
            <p>使用在线模型时，相关代码会发给所选服务商。请移除含密钥或其他敏感信息的文件。</p>
          </div>}
          <label>项目名称<input required maxLength={80} placeholder="输入名称，或从本地导入" value={name} onChange={e => setName(e.target.value)} /></label>
        </fieldset>
        {error && <div className="form-error" role="alert">{error}</div>}
      </div>
      <footer className="modal-actions"><span className="spacer"/>
        <button className="secondary" type="button" disabled={busy} onClick={close}>取消</button>
        <button className="primary" disabled={busy || !name.trim()}>{busy ? <Busy/> : <FolderPlus/>}
          {files.length ? "导入项目" : "创建空项目"}
        </button>
      </footer>
    </form>
  </Dialog>;
}

interface ProjectFilesProps {
  project: Project; files: string[]; close: () => void; refresh: () => void;
  insert: (name: string) => void; create: () => void;
}
export function ProjectFiles({ project, files, close, insert, refresh, create }: ProjectFilesProps) {
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState("");
  const [content, setContent] = useState<string>();
  const [error, setError] = useState("");
  useEffect(() => {
    setError(""); setContent(undefined);
    if (!selected) return;
    const controller = new AbortController();
    api<{content: string}>("/projects/" + project.id + "/file?path=" + encodeURIComponent(selected), "GET", undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) setContent(data.content); })
      .catch(err => { if (!controller.signal.aborted) setError(errorText(err)); });
    return () => controller.abort();
  }, [selected, project.id]);
  const filtered = files.filter(p => p.toLowerCase().includes(search.trim().toLowerCase()));
  const download = () => {
    const url = URL.createObjectURL(new Blob([content!], { type: "text/plain" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = selected.split("/").pop()!;
    a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return <aside className={"file-panel " + (selected ? "preview" : "")} aria-label="项目文件">
    <header className="bar">
      {selected && <button className="icon-button" onClick={() => setSelected("")} aria-label="返回文件列表"><ArrowLeft/></button>}
      <strong className="clip" title={selected}>{selected || "项目文件"}</strong>
      <span className="spacer"/>
      {selected ?
        <button className="icon-button" title="下载文件" aria-label="下载文件" disabled={content === undefined} onClick={download}><Download/></button>
        : <button className="icon-button" title="刷新文件" onClick={refresh} aria-label="刷新文件"><RefreshCw/></button>}
      <button className="icon-button" onClick={close} aria-label="关闭文件面板"><X/></button>
    </header>
    {selected ? <>
      {error ? <div className="form-error" role="alert">{error}</div> : content === undefined ? <Busy/> :
        <pre className="file-code">{content || "（空文件）"}</pre>}
      <button className="secondary file-cite" onClick={() => insert(selected)}><AtSign/>引用到对话</button>
    </> : <>
      <div className="entry file-search"><Search/><input value={search} placeholder="查找文件" onChange={e => setSearch(e.target.value)} /></div>
      <div className="file-list">
        {filtered.map(file => <div className="file-row" key={file}>
          <button onClick={() => setSelected(file)} title={file}><FileCode2/><span className="clip">{file}</span><ChevronRight/></button>
          <button className="icon-button" title="引用到对话" aria-label={"引用 " + file} onClick={() => insert(file)}><AtSign/></button>
        </div>)}
        {files.length === 0 ? <div className="empty-files"><FolderOpen/><p>这个项目还没有文件</p>
          <button className="text-link" onClick={create}>从本地导入项目</button></div>
          : filtered.length === 0 && <p className="empty-label">未找到匹配文件</p>}
      </div>
    </>}
  </aside>;
}
