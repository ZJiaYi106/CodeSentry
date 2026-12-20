import { useEffect, useRef, useState } from "react";
import { ApiError, errorText } from "../lib/api";
import type { ModelCheck } from "../types";

type Queue = { ids: string[]; index: number };
type Probe = (id: string, signal: AbortSignal) => Promise<ModelCheck>;

// Run sequentially. Closing the dialog or switching accounts also stops the queue.
export function useModelTests() {
  const controller = useRef<AbortController>();
  const [queue, setQueue] = useState<Queue>();
  useEffect(() => () => controller.current?.abort(), []);

  const run = async (ids: string[], probe: Probe, record: (id: string, result: ModelCheck) => void) => {
    if (controller.current || !ids.length) return;
    const active = new AbortController();
    controller.current = active;
    try {
      for (const [index, id] of ids.entries()) {
        if (active.signal.aborted) return;
        setQueue({ ids, index });
        const timer = AbortSignal.timeout(50000);
        let result: ModelCheck;
        try {
          result = await probe(id, AbortSignal.any([active.signal, timer]));
        } catch (error) {
          if (active.signal.aborted || (error instanceof ApiError && error.status === 401)) return;
          result = {
            ok: false, checked_at: Date.now() / 1000,
            error: timer.aborted ? "测速超时，请稍后重试" : errorText(error),
          };
        }
        if (!active.signal.aborted) record(id, result);
      }
    } finally {
      if (controller.current === active) {
        controller.current = undefined;
        setQueue(undefined);
      }
    }
  };
  return { queue, run, stop: () => controller.current?.abort() };
}
