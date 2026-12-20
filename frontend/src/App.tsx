import { useCallback, useEffect, useState } from "react";
import type { Account } from "./types";
import { ApiError, errorText, identify, request } from "./lib/api";
import { Busy } from "./components/UI";
import Auth from "./components/Auth";
import Workspace from "./components/Workspace";
import "./App.css";

function announce() {
  // Only a change notification is shared. Each tab checks its own HttpOnly session.
  if (typeof BroadcastChannel === "undefined") return;
  const channel = new BroadcastChannel("codesentry-auth");
  channel.postMessage("changed");
  channel.close();
}

export default function App() {
  const [user, setUser] = useState<Account | null>();
  const [notice, setNotice] = useState("");
  const [dark, setDark] = useState(() => localStorage.getItem("cs-theme") === "dark");
  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    localStorage.setItem("cs-theme", dark ? "dark" : "light");
  }, [dark]);
  const update = useCallback((next: Account | null, message = "") => {
    identify(next); setNotice(message); setUser(next);
  }, []);
  useEffect(() => {
    let active = true;
    let pending: AbortController | undefined;
    const check = async () => {
      if (document.hidden && user !== undefined) return;
      pending?.abort();
      const controller = new AbortController();
      pending = controller;
      try {
        const current = await request<Account | null>("/api/v1/auth/session", "GET", undefined,
          AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]), true);
        if (active && !controller.signal.aborted && (user === undefined || current?.id !== user?.id)) {
          update(current, !current && user ? "登录已过期，请重新登录" : "");
        }
      } catch (err) {
        if (!active || controller.signal.aborted) return;
        if (err instanceof ApiError && err.status === 401) {
          if (user !== null) update(null, user ? "登录已失效，请重新登录" : "");
        } else if (user === undefined) update(null, errorText(err));
      }
    };
    const leave = () => {
      pending?.abort();
      update(null, "登录已过期或账号已切换，请重新登录");
    };
    const channel = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel("codesentry-auth");
    // Drop drafts and close the old stream immediately on account change.
    if (channel) channel.onmessage = leave;
    if (user === undefined) void check();
    const timer = user ? window.setInterval(check, 60000) : undefined;
    window.addEventListener("codesentry:expired", leave);
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", check);
    return () => {
      active = false; pending?.abort();
      window.clearInterval(timer);
      channel?.close();
      window.removeEventListener("codesentry:expired", leave);
      window.removeEventListener("focus", check);
      document.removeEventListener("visibilitychange", check);
    };
  }, [user, update]);
  const theme = { dark, toggle: () => setDark(value => !value) };
  if (user === undefined) return <div className="boot"><Busy label="正在检查登录状态" /></div>;
  if (!user) return <Auth {...theme} notice={notice} onEnter={next => { update(next); announce(); }} />;
  return <Workspace key={user.id} user={user} {...theme} onExit={() => { update(null); announce(); }} />;
}
