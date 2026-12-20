import { useCallback, useEffect, useRef, useState } from "react";
import { API_BASE, options, post, requireOk } from "../lib/api";
import { readSSE } from "../lib/sse";
import { applyEvent, initialTask } from "../lib/taskState";
import type { ApprovalUpdate, Selection, SSEEvent } from "../types";

const TASKS = "/api/v1/tasks";
const IDLE_TIMEOUT_MS = 90_000;

interface TaskRequest extends Partial<Selection> {
  task: string;
  workspace_root?: string;
  followup_of?: string;
}

interface Session {
  controller: AbortController;
  taskId: string | null;
  submitting: Set<string>;
}

function errorText(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

export function useSSE() {
  const [state, setState] = useState(initialTask);
  const active = useRef<Session | null>(null);

  const receive = useCallback((event: SSEEvent) => {
    const timestamp = new Date().toISOString();
    setState((prev) => applyEvent(prev, event, timestamp));
  }, []);

  // A new task or a replay owns the whole lifecycle, starting with the POST.
  // Late responses from a previous session cannot update the current view.
  const reset = useCallback(() => {
    active.current?.controller.abort();
    active.current = null;
    setState(initialTask);
  }, []);

  const begin = useCallback(async (input: TaskRequest | { taskId: string }) => {
    active.current?.controller.abort();
    const controller = new AbortController();
    const { signal } = controller;
    const session: Session = {
      controller, taskId: "taskId" in input ? input.taskId : null, submitting: new Set(),
    };
    active.current = session;
    if ("taskId" in input) {
      setState({ ...initialTask, taskId: input.taskId, running: true });
    } else {
      setState({ ...initialTask, running: true });
    }

    const fail = (error: string) => {
      if (signal.aborted) return;
      setState((prev) => ({
        ...prev, error, connected: false, running: false, canReconnect: Boolean(session.taskId),
      }));
    };
    let timer: ReturnType<typeof setTimeout> | undefined;
    const watch = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        fail("90 秒内没有收到响应，请检查连接后重试。");
        controller.abort();
      }, IDLE_TIMEOUT_MS);
    };
    watch();
    signal.addEventListener("abort", () => clearTimeout(timer), { once: true });

    const subscribe = async (taskId: string) => {
      try {
        const response = await fetch(`${API_BASE}${TASKS}/${encodeURIComponent(taskId)}/stream`, options(signal));
        if (signal.aborted) return;
        await requireOk(response);
        if (signal.aborted) return;
        const contentType = response.headers.get("content-type")?.split(";")[0].trim().toLowerCase();
        if (!response.body || contentType !== "text/event-stream") {
          throw new Error("服务未返回有效的任务事件流");
        }
        // This endpoint replays the full history, including any pending approval.
        setState({ ...initialTask, taskId, connected: true, running: true });
        watch();
        for await (const event of readSSE(response.body, signal, watch)) {
          if (signal.aborted) return;
          receive(event);
          if (event.type === "done" || event.type === "error") return;
        }
        fail("连接已中断，尚未收到任务结果。");
      } catch (error) {
        fail(`无法接收任务进度。 ${errorText(error)}`);
      } finally {
        clearTimeout(timer);
      }
    };

    try {
      if ("task" in input) {
        const result = await post<{ task_id: string }>(TASKS, input, signal);
        if (signal.aborted) return null;
        if (typeof result?.task_id !== "string" || !result.task_id.trim()) {
          throw new Error("服务未返回任务 ID");
        }
        session.taskId = result.task_id;
        setState((prev) => ({ ...prev, taskId: result.task_id }));
      }
      if (session.taskId) void subscribe(session.taskId);
      return session.taskId;
    } catch (error) {
      clearTimeout(timer);
      fail(`无法创建任务。 ${errorText(error)}`);
      return null;
    }
  }, [receive]);

  const startTask = useCallback((task: string, workspace?: string, followupOf?: string, selection?: Selection) => begin({
    ...selection,
    task, workspace_root: workspace?.trim() || undefined, followup_of: followupOf,
  }), [begin]);

  const openTask = useCallback((taskId: string) => begin({ taskId }), [begin]);

  const reconnect = () => {
    if (state.canReconnect && state.taskId) void begin({ taskId: state.taskId });
  };

  const resolveApproval = useCallback(async (taskId: string, id: string, action: "approve" | "reject") => {
    const session = active.current;
    if (!session || taskId !== session.taskId || session.submitting.has(id)) return;
    const { signal } = session.controller;
    if (signal.aborted) return;
    const updatePending = (submitting: boolean, error?: string) => {
      setState((prev) => ({
        ...prev,
        approvals: prev.approvals.map((a) =>
          a.id === id && a.status === "pending" ? { ...a, submitting, error } : a),
      }));
    };
    session.submitting.add(id);
    updatePending(true);
    try {
      const result = await post<{ approval: ApprovalUpdate }>(
        `${TASKS}/${encodeURIComponent(taskId)}/approve`,
        { approval_id: id, action },
        AbortSignal.any([signal, AbortSignal.timeout(15_000)]),
      );
      if (signal.aborted) return;
      const approval = result?.approval;
      if (approval?.id !== id || !["approved", "rejected", "auto_approved"].includes(approval.status || "")) {
        throw new Error("服务未确认本次审批");
      }
      receive({ type: "approval_resolved", data: approval });
    } catch (error) {
      if (!signal.aborted) updatePending(false, `审批提交失败。 ${errorText(error)}`);
    } finally {
      session.submitting.delete(id);
    }
  }, [receive]);

  useEffect(() => () => active.current?.controller.abort(), []);

  return { ...state, startTask, openTask, reset, reconnect, resolveApproval };
}
