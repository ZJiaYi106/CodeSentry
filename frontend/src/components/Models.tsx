import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  ArrowLeft, Box, BrainCircuit, Check, ChevronDown, CircleAlert, Gauge, KeyRound, ListFilter, Plus,
  PlugZap, Server, Trash2, ShieldCheck, Square, Star,
} from "lucide-react";
import { api, errorText } from "../lib/api";
import { checkSummary, modelEndpoint, recommend, savedModels, strengths } from "../lib/models";
import { useModelTests } from "../hooks/useModelTests";
import type { Effort, ModelCatalog, ModelCheck, ModelDiscovery, ModelProfile, Provider } from "../types";
import ModelBenchmark, { CheckDetails } from "./ModelBenchmark";
import { Busy, Dialog } from "./UI";

type Template = { title: string; provider: Provider; url: string; example: string };
const presets: Template[] = [
  { title: "OpenAI", provider: "openai", url: "https://api.openai.com/v1", example: "gpt-4o" },
  { title: "Anthropic", provider: "anthropic", url: "https://api.anthropic.com", example: "claude-sonnet-4-5" },
  { title: "智谱 GLM", provider: "openai", url: "https://open.bigmodel.cn/api/paas/v4", example: "glm-4.7" },
  { title: "DeepSeek", provider: "openai", url: "https://api.deepseek.com/v1", example: "deepseek-chat" },
  { title: "通义千问", provider: "openai", url: "https://dashscope.aliyuncs.com/compatible-mode/v1", example: "qwen-plus" },
  { title: "Moonshot", provider: "openai", url: "https://api.moonshot.cn/v1", example: "kimi-k2.5" },
  { title: "OpenRouter", provider: "openai", url: "https://openrouter.ai/api/v1", example: "openai/gpt-4o" },
  { title: "自定义接口 · 中转站", provider: "openai", url: "", example: "" },
];

interface Props {
  catalog: ModelCatalog;
  current: string;
  close: () => void;
  refresh: (selected?: string) => Promise<void>;
  onCheck: (id: string, check: ModelCheck) => void;
  onUse: (id: string) => void;
}

export default function Models({ catalog, current, close, refresh, onCheck, onUse }: Props) {
  const [editing, setEditing] = useState(current || catalog.default_id || "");
  const [compare, setCompare] = useState(false);
  const [busy, setBusy] = useState(false);
  const tests = useModelTests();
  const profile = catalog.models.find(model => model.id === editing);
  const options = savedModels(catalog.models);
  const best = recommend(options);
  const locked = busy || !!tests.queue;
  const edit = (id: string) => { setCompare(false); setEditing(id); };

  return <Dialog title="模型设置" onClose={close} kind="models-modal" busy={busy}>
    <div className="model-layout">
      <nav aria-label="我的模型">
        <button className={"add-model" + (!profile && !compare ? " selected" : "")} disabled={locked}
          onClick={() => edit("")}><Plus/>添加模型</button>
        {!!options.length && <button className={"compare-models" + (compare ? " selected" : "")}
          disabled={locked} onClick={() => setCompare(true)}><Gauge/>测速对比</button>}
        {!!options.length && <div className="kicker">我的模型</div>}
        {catalog.models.map(m =>
          <button key={m.id} disabled={locked} className={"model-item " + (m.id === editing && !compare ? "selected" : "")}
            onClick={() => edit(m.id)} title={m.label + " · " + checkSummary(m.last_test)}>
            <Box/><span className="model-nav-text"><span className="clip">{m.label}</span>
              <small className="clip">{best?.item.id === m.id && <b>测速推荐 · </b>}{checkSummary(m.last_test)}</small></span>
            {catalog.default_id === m.id && <Star fill="currentColor" className="default-mark" aria-label="默认模型"/>}
          </button>)}
        <p className="privacy"><ShieldCheck/>模型配置仅对当前账号可见</p>
      </nav>
      {compare
        ? <ModelBenchmark title="已保存模型测速" subtitle="按各模型保存的思考强度测试" items={options} current={current}
            queue={tests.queue} stop={tests.stop} back={() => setCompare(false)}
            test={ids => void tests.run(ids, (id, signal) => api<ModelCheck>("/models/" + id + "/test", "POST", undefined, signal), onCheck)}
            choose={item => { onUse(item.id); close(); }}/>
        : <ModelForm {...{profile, catalog, close, refresh, busy, setBusy, setEditing, tests, onCheck}} key={editing || "create"} />}
    </div>
  </Dialog>;
}

function ModelForm({ profile, catalog, close, refresh, busy, setBusy, setEditing, tests, onCheck }: Omit<Props, "current" | "onUse"> & {
  profile?: ModelProfile;
  busy: boolean;
  setBusy: (busy: boolean) => void;
  setEditing: (id: string) => void;
  tests: ReturnType<typeof useModelTests>;
}) {
  const initial = profile ? (presets.find(p => p.url === profile.base_url && p.provider === profile.provider) || presets[presets.length - 1]!) : presets[0];
  const [preset, setPreset] = useState(initial);
  const [provider, setProvider] = useState<Provider>(profile?.provider || initial.provider);
  const [base, setBase] = useState(profile?.base_url || initial.url);
  const [autoVersion, setAutoVersion] = useState(true);
  const [model, setModel] = useState(profile?.model || "");
  const [name, setName] = useState(profile?.label || "");
  const [key, setKey] = useState("");
  const [effort, setEffort] = useState<Effort>(profile?.reasoning_effort || "auto");
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState("");
  const [discovery, setDiscovery] = useState<ModelDiscovery>();
  const [showList, setShowList] = useState(false);
  const [pulling, setPulling] = useState(false);
  const [checks, setChecks] = useState<Map<string, ModelCheck>>(new Map());
  const feedback = useRef<HTMLDivElement>(null);
  const isDefault = !!profile && profile.id === catalog.default_id;
  const [makeDefault, setDefault] = useState(isDefault || !catalog.models.length);
  const { url, canVersion, sameEndpoint } = modelEndpoint(base, provider, profile, autoVersion);
  const reuse = profile?.has_key && sameEndpoint;
  const sameProfile = sameEndpoint && !key.trim() && effort === profile?.reasoning_effort;
  const connected = !!(url && (key.trim() || reuse || provider === "hermes"));
  const valid = connected && !!model.trim();
  const locked = busy || !!tests.queue;
  const checked = (id: string) => checks.get(id) ?? (sameProfile && profile?.model === id ? profile.last_test : null);
  const result = checked(model.trim());
  const showResult = useRef(false);
  useEffect(() => {
    if (showResult.current && !locked && !showList) {
      feedback.current?.scrollIntoView({ block: "nearest" });
      showResult.current = false;
    }
  }, [result, error, locked, showList]);

  const connection = () => ({ provider, base_url: url, api_key: key.trim() || undefined });
  const data = () => ({
    ...connection(), model: model.trim(), label: name.trim() || model.trim().slice(0, 60),
    reasoning_effort: effort, make_default: makeDefault,
  });
  const invalidate = () => { setChecks(new Map()); setDiscovery(undefined); setError(""); };
  const execute = async (work: () => Promise<void>) => {
    setError(""); setBusy(true);
    try { await work(); }
    catch (e) {
      showResult.current = true;
      setError(e instanceof DOMException && e.name === "TimeoutError" ? "模型服务响应超时，请稍后再试" : errorText(e));
    }
    finally { setBusy(false); setPulling(false); }
  };
  const save = (e: FormEvent) => {
    e.preventDefault();
    if (!valid || locked) return;
    void execute(async () => {
      const saved = await api<ModelProfile>(profile ? "/models/" + profile.id : "/models",
        profile ? "PUT" : "POST", data());
      setKey("");
      await refresh(saved.id);
      close();
    });
  };
  const discover = () => {
    setPulling(true);
    void execute(async () => {
      const list = await api<ModelDiscovery>("/models/discover", "POST",
        { ...connection(), existing_id: profile?.id }, AbortSignal.timeout(20000));
      setDiscovery(list); setShowList(true);
    });
  };
  const test = (ids: string[]) => {
    setError("");
    if (!showList) showResult.current = true;
    void tests.run(ids, (id, signal) => api<ModelCheck>("/models/test", "POST", {
      ...connection(), model: id, existing_id: profile?.id, reasoning_effort: effort,
    }, signal), (id, check) => {
      setChecks(previous => new Map(previous).set(id, check));
      if (sameProfile && profile?.model === id) onCheck(profile.id, check);
    });
  };
  const remove = () => void execute(async () => {
    await api("/models/" + profile!.id, "DELETE");
    setKey("");
    await refresh();
    setEditing("");
  });
  const select = (value: string) => {
    const next = presets.find(p => p.title === value)!;
    setPreset(next); setBase(next.url); setProvider(next.provider); setModel(""); setKey("");
    setAutoVersion(true); setEffort("auto"); invalidate();
    if (!profile) setName("");
  };
  const chooseModel = (id: string) => {
    if (name === model) setName("");
    setModel(id); setShowList(false); setError("");
    showResult.current = Boolean(checked(id));
  };

  if (showList && discovery) {
    const summary = ["目录已连接", discovery.models.length + " 个模型", discovery.latency_ms + " ms",
      "思考 " + strengths.find(s => s.id === effort)?.label];
    if (discovery.filtered) summary.push("已过滤 " + discovery.filtered + " 项");
    if (discovery.truncated) summary.push("列表已截断");
    return <ModelBenchmark title="可用模型" subtitle={summary.join(" · ")}
      items={discovery.models.map(id => ({ id, label: id, check: checked(id) }))} current={model}
      queue={tests.queue} stop={tests.stop} test={test} refresh={discover} refreshing={pulling} error={error}
      choose={item => chooseModel(item.id)} back={() => {setShowList(false); setError("");}}/>;
  }

  return <form className="model-form" onSubmit={save} onChange={() => setError("")}>
    <div className="form-body">
      <div className="form-heading"><h3>{profile ? "编辑模型" : "添加模型"}</h3>
        {profile && !confirm && <button type="button" className="quiet danger-text" disabled={locked} onClick={() => setConfirm(true)}><Trash2/>删除</button>}
      </div>
      {confirm ? <div className="delete-check">
        <CircleAlert/>
        <h3>删除「{profile!.label}」？</h3>
        <p>将同时移除保存的密钥，已有的任务记录会保留。</p>
        <div className="row">
          <button type="button" disabled={busy} className="secondary" onClick={() => setConfirm(false)}><ArrowLeft/>返回</button>
          <button type="button" disabled={busy} className="primary danger" onClick={remove}>确认删除</button>
        </div>
      </div> : <fieldset disabled={locked}>
        <div className="two-fields">
          <label>服务商
            <span className="select-box">
              <select value={preset.title} onChange={e => select(e.target.value)}>
                {presets.map(p => <option key={p.title}>{p.title}</option>)}
              </select><ChevronDown/>
            </span>
          </label>
          <label>接口协议
            <span className="select-box">
              <select value={provider} onChange={e => { setKey(""); setAutoVersion(true); setProvider(e.target.value as Provider); invalidate(); }}>
                <option value="openai">OpenAI 兼容</option>
                <option value="anthropic">Anthropic</option>
                <option value="hermes">Hermes · 本地兼容</option>
              </select><ChevronDown/>
            </span>
          </label>
        </div>
        <label>接口地址 · Base URL
          <span className="entry"><Server/><input required type="url" maxLength={512} placeholder="https://relay.example.com/v1"
            value={base} onChange={e => {setBase(e.target.value); setAutoVersion(true); setKey(""); invalidate();}} /></span>
        </label>
        {(!preset.url || base !== preset.url) && <div className="relay-note">
          {canVersion && <label className="check">
            <input type="checkbox" checked={autoVersion} onChange={e => {
              setAutoVersion(e.target.checked); setKey(""); invalidate();
            }} />自动补全 /v1
            <code>{url}</code>
          </label>}
          <p>可直接使用公网 HTTPS 中转站。请确认地址可信，服务商会收到密钥，执行任务时还会收到对话和相关代码。</p>
        </div>}
        <div className="model-key">
          <label>API Key
            <span className="entry"><KeyRound/><input type="password" maxLength={4096} autoComplete="new-password"
              placeholder={reuse ? "已保存 · 留空保留现有密钥" : provider === "hermes" ? "本地接口可留空" : "输入服务商提供的 API Key"}
              value={key} required={!reuse && provider !== "hermes"} onChange={e => {setKey(e.target.value); invalidate();}} /></span>
          </label>
          <button type="button" disabled={!connected} className="secondary discover"
            onClick={discovery ? () => setShowList(true) : discover}>
            {pulling ? <Busy/> : <ListFilter/>}{discovery ? "查看模型 (" + discovery.models.length + ")" : "拉取模型"}
          </button>
        </div>
        <p className="field-note">密钥加密保存在服务端。拉取列表不生成内容，测速会调用模型，可能产生费用。</p>
        <div className="two-fields model-names">
          <label>模型 ID<input required maxLength={160} value={model} placeholder={preset.example || "输入模型标识"}
            onChange={e => setModel(e.target.value)} /></label>
          <label>显示名称<input value={name} maxLength={60} placeholder="默认使用模型 ID" onChange={e => setName(e.target.value)} /></label>
        </div>
        <div className="effort-row">
          <span><BrainCircuit/>思考强度</span>
          <div className="strength" role="group" aria-label="默认思考强度">
            {strengths.map(option => <button key={option.id} type="button" title={option.description}
              aria-pressed={option.id === effort} onClick={() => {
                if (option.id !== effort) { setEffort(option.id); setChecks(new Map()); setError(""); }
              }}>{option.label}</button>)}
          </div>
        </div>
        <p className="field-note">{effort === "auto" ? "自动跟随模型默认值，不额外发送思考参数。" :
          "仅部分模型支持调整。强度越高，耗时和费用可能越高。若接口报错，请切回自动。"}</p>
        <label className="check"><input type="checkbox" checked={makeDefault} disabled={isDefault || !catalog.models.length}
          onChange={e => setDefault(e.target.checked)} />设为默认模型</label>
      </fieldset>}
      <div ref={feedback}>
        {!confirm && result && !tests.queue && <CheckDetails result={result}/>}
        {error && <div className="form-error" role="alert">{error}</div>}
      </div>
    </div>
    {!confirm && <footer className="modal-actions">
      {tests.queue ? <button type="button" className="quiet" onClick={tests.stop}><Square/>停止测速</button> :
        <button type="button" className="quiet" disabled={!valid || busy} title="发送一条简短测试消息，测量首字延迟与 TPS" onClick={() => test([model.trim()])}>
          <PlugZap/>测试连接
        </button>}
      <span className="spacer"/>
      {tests.queue && <Busy label="正在测速"/>}
      <button type="button" className="secondary" onClick={close} disabled={busy}>取消</button>
      <button className="primary" type="submit" disabled={!valid || locked}>{busy && !pulling ? <Busy /> : <Check/>}保存并使用</button>
    </footer>}
  </form>;
}
