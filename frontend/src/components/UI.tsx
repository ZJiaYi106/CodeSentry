import { useEffect, useRef, type ReactNode } from "react";
import { LoaderCircle, Moon, Sun, X } from "lucide-react";

export function Brand() {
  return <div className="brand"><img src="/codesentry.svg" alt="" width={30} height={30} />CodeSentry</div>;
}

export function ThemeButton({ dark, toggle }: { dark: boolean; toggle: () => void }) {
  const label = dark ? "切换到浅色模式" : "切换到深色模式";
  return <button type="button" className="icon-button" title={label} aria-label={label} onClick={toggle}>
    {dark ? <Sun /> : <Moon />}
  </button>;
}

export function Busy({ label = "正在加载" }: { label?: string }) {
  return <LoaderCircle className="spin" role="status" aria-label={label} />;
}

export function Dialog({ title, onClose, children, kind = "", busy = false }: {
  title: string; onClose: () => void; children: ReactNode; kind?: string; busy?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const popup = ref.current!;
    popup.showModal();
    return () => popup.close();
  }, []);
  return <dialog className={"modal " + kind} ref={ref} aria-label={title}
    onCancel={e => { e.preventDefault(); if (!busy) onClose(); }}
    onClick={e => { if (e.target === ref.current && !busy) onClose(); }}>
    <div className="modal-surface">
      <header className="modal-header">
        <h2>{title}</h2>
        <button type="button" className="icon-button" onClick={onClose} disabled={busy} aria-label="关闭"><X /></button>
      </header>
      {children}
    </div>
  </dialog>;
}
