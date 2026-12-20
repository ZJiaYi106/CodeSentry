import { useState, type FormEvent } from "react";
import { ArrowRight, Check, Eye, EyeOff, LockKeyhole, UserRound } from "lucide-react";
import type { Account } from "../types";
import { errorText, request } from "../lib/api";
import Artwork from "./Artwork";
import { Brand, Busy, ThemeButton } from "./UI";

const messages = [
  ["读懂项目，动手写代码", "在同一个工作台里分析代码、审查变更、跟进任务。"],
  ["选择你熟悉的模型", "接入自己的 API Key，随时为不同任务切换模型。"],
  ["每次修改，由你确认", "在专属项目副本中工作，原文件和候选版本分开保存。"],
];

interface Props {
  onEnter: (user: Account) => void;
  dark: boolean;
  toggle: () => void;
  notice: string;
}

export default function Auth({ onEnter, dark, toggle, notice }: Props) {
  const [slide, setSlide] = useState(0);
  const [register, setRegister] = useState(false);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(notice);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (register && password !== confirm) { setError("两次输入的密码不一致"); return; }
    setBusy(true); setError("");
    try {
      const route = register ? "/auth/register" : "/auth/login";
      const user = await request<Account>("/api/v1" + route, "POST", { username, password }, AbortSignal.timeout(15000), true);
      onEnter(user);
    } catch (err) { setError(errorText(err)); }
    finally { setBusy(false); }
  };
  return <main className="auth">
    <section className="auth-art">
      <Brand />
      <Artwork slide={slide} />
      <div className="auth-caption">
        <h2>{messages[slide][0]}</h2>
        <p>{messages[slide][1]}</p>
        <div className="slides">
          {messages.map(([name], i) => <button key={name} onClick={() => setSlide(i)} aria-label={name} aria-pressed={slide === i} />)}
        </div>
      </div>
    </section>
    <section className="auth-content">
      <div className="auth-top"><Brand /><ThemeButton dark={dark} toggle={toggle} /></div>
      <form onSubmit={submit} className="auth-form" key={String(register)}>
        <h1>{register ? "创建账号" : "欢迎回来"}</h1>
        <p>{register ? "注册 CodeSentry，创建你的专属工作空间" : "登录 CodeSentry，继续你的编程任务"}</p>
        <label htmlFor="username">用户名</label>
        <div className="entry">
          <UserRound />
          <input id="username" required minLength={2} maxLength={40} autoComplete="username" autoCapitalize="none"
            value={username} onChange={e => setUsername(e.target.value)}
            placeholder={register ? "2–40 个字符，支持中文" : "请输入用户名"} />
        </div>
        <label htmlFor="password">密码</label>
        <div className="entry">
          <LockKeyhole />
          <input id="password" type={show ? "text" : "password"} required minLength={8} maxLength={128}
            autoComplete={register ? "new-password" : "current-password"} placeholder={register ? "至少 8 个字符" : "请输入密码"}
            value={password} onChange={e => setPassword(e.target.value)} />
          <button className="icon-button" type="button" onClick={() => setShow(!show)} aria-label={show ? "隐藏密码" : "显示密码"}>
            {show ? <EyeOff/> : <Eye/>}
          </button>
        </div>
        {register && <>
          <label htmlFor="repeat">确认密码</label>
          <div className="entry">
            <LockKeyhole />
            <input id="repeat" required type={show ? "text" : "password"} autoComplete="new-password"
              placeholder="再次输入密码" value={confirm} onChange={e => setConfirm(e.target.value)} />
            {confirm && password === confirm && <Check className="success-text" />}
          </div>
        </>}
        {error && <div role="alert" className="form-error">{error}</div>}
        <button className="primary auth-submit" disabled={busy} type="submit">
          {register ? "注册并进入工作台" : "登录"}{busy ? <Busy /> : <ArrowRight />}
        </button>
        <div className="auth-switch">{register ? "已有账号？" : "还没有账号？"}
          <button type="button" className="text-link" disabled={busy} onClick={() => {
            setRegister(!register); setPassword(""); setConfirm(""); setError(""); setShow(false);
          }}>{register ? "返回登录" : "立即注册"}</button>
        </div>
      </form>
    </section>
  </main>;
}
