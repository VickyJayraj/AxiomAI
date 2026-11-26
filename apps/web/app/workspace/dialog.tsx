"use client";

import { useEffect, useRef, useId, type ReactNode } from "react";
import { X } from "lucide-react";

export function Dialog({ title, children, close, wide }: { title: string; children: ReactNode; close: () => void; wide?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => { ref.current?.showModal(); }, []);
  return <dialog ref={ref} className={wide ? "wide" : ""} aria-labelledby={id} onCancel={event => {
    event.preventDefault(); close();
  }}><div className="dialog-head"><h2 id={id}>{title}</h2><button aria-label="Close dialog" onClick={close}><X size={20}/></button></div>{children}</dialog>;
}
