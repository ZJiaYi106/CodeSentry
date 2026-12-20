import { useEffect, useRef, useState, type RefObject } from "react";
import {
  ArrowUp, AtSign, Bot, Box, BrainCircuit, Check, ChevronDown, CircleHelp, FileCode2, FolderPlus,
  ImagePlus, Layers3, MessageCircle, Plus, ListChecks, Settings2, Sparkles, Square, Unplug, Workflow, X,
} from "lucide-react";
import { imageTypes, pastedImages } from "../lib/images";
import { ImageStrip, type useTaskImages } from "./TaskImages";
import { codingStats, checkSummary, effortLabel, recommend, savedModels, strengths } from "../lib/models";
import type { Effort, Mode, ModelCatalog } from "../types";

export const modes = [
  { id: "agent", name: "Agent", description: "分析、修改、验收，失败时自动回修", icon: Bot },
  { id: "ask", name: "Ask", description: "只读问答，不修改文件", icon: MessageCircle },
  { id: "single", name: "单智能体", description: "按计划执行，未通过时重新规划", icon: Workflow },
] as const;

interface Props {
  images: ReturnType<typeof useTaskImages>;
  stats: ReturnType<typeof codingStats>;
  checks: string; setChecks: (value: string) => void;
  draft: string; setDraft: (value: string) => void;
  editor: RefObject<HTMLTextAreaElement>;
  mode: Mode; setMode: (m: Mode) => void;
  model: string; setModel: (id: string) => void; catalog: ModelCatalog;
  effort: Effort; setEffort: (value: Effort) => void;
  files: string[]; createProject: () => void; manage: () => void; openFiles: () => void;
  running: boolean; submitting: boolean; active: boolean;
  send: () => void; cancel: () => void;
}

export default function TaskInput(props: Props) {
  const { draft, setDraft, editor, files, mode, model, catalog, running, submitting, active } = props;
  const [menu, setMenu] = useState<"mode" | "model" | "effort" | "add" | "files" | null>(null);
  const [checking, setChecking] = useState(false);
  const anchor = useRef<HTMLDivElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const { images } = props;
  const modeEntry = modes.find(m => m.id === mode)!;
  const selected = catalog.models.find(m => m.id === model);
  const best = recommend(savedModels(catalog.models));
  const query = draft.match(/(?:^|\s)@([^\s@]*)$/)?.[1];
  const matches = files.filter(f => f.toLowerCase().includes((query || "").toLowerCase())).slice(0, 30);
  const attach = (file: string) => {
    const before = query !== undefined ? draft.slice(0, -query.length - 1) : draft;
    setDraft(before + (before && !/\s$/.test(before) ? " " : "") + "@" + file + " "); setMenu(null); editor.current?.focus();
  };
  useEffect(() => {
    if (!menu) return;
    const outside = (e: PointerEvent) => {
      if (!anchor.current?.contains(e.target as Node)) setMenu(null);
    };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") setMenu(null); };
    document.addEventListener("pointerdown", outside); document.addEventListener("keydown", key);
    return () => { document.removeEventListener("pointerdown", outside); document.removeEventListener("keydown", key); };
  }, [menu]);
  useEffect(() => {
    const field = editor.current!;
    field.style.height = "0";
    field.style.height = Math.min(field.scrollHeight, 192) + "px";
  }, [draft, editor, active]);
  const canSend = !submitting && !images.pending && (images.urls.length ? !!selected : !!draft.trim());
  const send = () => {
    if (running || !canSend) return;
    setMenu(null); setChecking(false);
    props.send();
  };

  return <div className={"composer " + (active ? "docked" : "")} ref={anchor}>
    <input hidden type="file" ref={picker} multiple accept={imageTypes.join(",")} aria-label="选择图片"
      onChange={e => {
        images.add(Array.from(e.target.files || []));
        e.target.value = "";
        editor.current?.focus();
      }}/>
    <ImageStrip urls={images.urls} remove={submitting ? undefined : images.remove}/>
    {images.error && <div className="image-warning" role="alert">{images.error}
      <button type="button" className="icon-button" onClick={images.dismiss} aria-label="关闭图片提示"><X/></button>
    </div>}
    {images.urls.length > 0 && <div className="image-note">
      <span>{images.urls.length}/4</span>
      {selected ? <span className="clip" title={selected.label}>发送给「{selected.label}」，请确认模型支持图片</span> :
        <>离线模式无法识别图片 <button className="text-link" onClick={props.manage}>选择模型</button></>}
    </div>}
    <textarea ref={editor} rows={1} maxLength={10000} value={draft}
      placeholder={images.urls.length ? "描述图片中的问题，或直接发送…" :
        active ? "继续追问或粘贴图片…" : "描述任务，粘贴图片，输入 @ 引用项目文件…"}
      onPaste={e => {
        const files = pastedImages(e.clipboardData);
        if (!files.length) return;
        e.preventDefault();
        if (submitting) return;
        setMenu(null);
        images.add(files);
      }}
      aria-label="任务内容" onChange={e => {
        const value = e.target.value;
        setDraft(value);
        setMenu(/(?:^|\s)@[^\s@]*$/.test(value) ? "files" : null);
      }}
      onKeyDown={e => {
        if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing || e.keyCode === 229) return;
        e.preventDefault();
        if (menu === "files" && matches.length) attach(matches[0]);
        else send();
      }}/>
    {menu === "files" && <div className="popover mention-list">
      <div className="kicker">引用项目文件</div>
      {matches.map(file => <button key={file} onClick={() => attach(file)}><FileCode2/><span className="clip">{file}</span></button>)}
      {!matches.length && <p className="empty-label">{files.length ? "没有匹配的文件" : "当前项目还没有文件"}</p>}
      {!files.length && <button onClick={() => {setMenu(null); props.createProject();}}><FolderPlus/>导入本地项目</button>}
    </div>}
    {mode !== "ask" && !running && (checking || props.checks) && <div className="check-input">
      <ListChecks/><textarea aria-label="必跑验收命令" rows={2} value={props.checks} maxLength={1800}
        placeholder={"附加验收命令，每行一条，例如 python -m pytest tests/test_calc.py"}
        onChange={e => props.setChecks(e.target.value)} />
      <button type="button" className="quiet" onClick={() => {props.setChecks("");setChecking(false);}}>移除</button>
    </div>}
    <div className="composer-bar">
      <div className="menu-anchor">
        <button className="icon-button attach" aria-label="添加上下文" aria-expanded={menu === "add"} onClick={() => setMenu(menu === "add" ? null : "add")}><Plus/></button>
        {menu === "add" && <div className="popover">
          <button disabled={submitting} onClick={() => {setMenu(null); picker.current?.click();}}><ImagePlus/>添加图片</button>
          <button onClick={() => {setMenu(null); props.openFiles();}}><AtSign/>引用项目文件</button>
          {mode !== "ask" && <button onClick={() => {setMenu(null); setChecking(true);}}><ListChecks/>添加验收命令</button>}
          <button onClick={() => {setMenu(null); props.createProject();}}><FolderPlus/>新建或导入项目</button>
        </div>}
      </div>
      <div className="menu-anchor">
        <button className="choice mode" aria-label={"任务模式 " + modeEntry.name} aria-expanded={menu === "mode"}
          onClick={() => setMenu(menu === "mode" ? null : "mode")}><modeEntry.icon/>{modeEntry.name}<ChevronDown/></button>
        {menu === "mode" && <div className="popover modes">
          <div className="kicker">任务模式</div>
          {modes.map(m => <button key={m.id} onClick={() => {props.setMode(m.id); setMenu(null);}}>
            <m.icon/><span>{m.name}<small>{m.description}</small></span>{m.id === mode && <Check/>}
          </button>)}
        </div>}
      </div>
      <span className="spacer"/>
      {selected && <div className="menu-anchor effort-anchor">
        <button className="choice effort" aria-label={"思考强度 " + effortLabel(props.effort)}
          title="调整当前对话的思考强度" aria-expanded={menu === "effort"}
          onClick={() => setMenu(menu === "effort" ? null : "effort")}>
          <BrainCircuit/>{effortLabel(props.effort)}<ChevronDown/>
        </button>
        {menu === "effort" && <div className="popover effort-menu">
          <div className="kicker">当前对话 · 思考强度</div>
          {strengths.map(item => <button key={item.id} onClick={() => {props.setEffort(item.id); setMenu(null);}}>
            <span>{item.label}{item.id === selected.reasoning_effort && <em> · 已保存</em>}
              <small>{item.description}</small></span>{item.id === props.effort && <Check/>}
          </button>)}
        </div>}
      </div>}
      <div className="menu-anchor model-anchor">
        <button className="choice model" aria-label="切换模型" aria-expanded={menu === "model"}
          onClick={() => setMenu(menu === "model" ? null : "model")}>
          {selected ? <Box/> : <Layers3/>}<span className="clip">{selected?.label || "离线模式"}</span><ChevronDown/>
        </button>
        {menu === "model" && <div className="popover models">
          <div className="kicker">本次任务使用</div>
          <div className="choices">
            {catalog.models.map(m => {
              const stats = props.stats.byId.get(m.id);
              return <button key={m.id} onClick={() => {props.setModel(m.id); setMenu(null);}}>
              <Sparkles/><span className="clip">{m.label}<small className="clip">{m.last_test ? checkSummary(m.last_test) : m.model}</small>
                {stats && stats.count > 0 && <small className="clip" title="当前项目和模式，按保存的思考强度统计，排除环境阻塞">
                  验收通过 {stats.passed}/{stats.count} · 回修成功 {stats.repaired}
                </small>}</span>
              {props.stats.best === m.id ? <em className="fastest" title="本项目验收通过率较高，每个参与比较的配置至少有 3 次记录">项目推荐</em> : best?.item.id === m.id && <em className="fastest" title={best.reason}>响应快</em>}
              {m.id === catalog.default_id && <em>默认</em>}{m.id === model && <Check/>}
            </button>;})}
            <button onClick={() => {props.setModel(""); setMenu(null);}}>
              <Unplug/><span>离线模式<small>仅按规则分析，不生成补丁</small></span>{!selected && <Check/>}
            </button>
          </div>
          <div className="divider"/>
          <button className="manage" onClick={() => { setMenu(null); props.manage(); }}><Settings2/>管理模型</button>
        </div>}
      </div>
      {running ? <button className="send stop" disabled={submitting} aria-label="停止任务" onClick={props.cancel}><Square fill="currentColor"/></button>
        : <button className="send" disabled={!canSend} aria-label="发送任务" title="发送任务 (Enter)" onClick={send}><ArrowUp/></button>}
    </div>
    {draft.length > 9600 && <span className="count"><CircleHelp/>{draft.length} / 10000</span>}
  </div>;
}
