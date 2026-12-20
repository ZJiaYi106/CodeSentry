import type { GoalState, ApprovalRequest, SSEEvent, TaskOutcome, TimelineEvent, ToolCall } from "../types";
import { describeToolCall } from "./describe";

export interface TaskState {
  taskId: string | null;
  events: TimelineEvent[];
  plan: TimelineEvent | null;
  toolCalls: ToolCall[];
  approvals: ApprovalRequest[];
  summary: string | null;
  goal?: GoalState;
  paused?: boolean;
  outcome?: TaskOutcome;
  error: string | null;
  connected: boolean;
  running: boolean;
  canReconnect: boolean;
}

export const initialTask: TaskState = {
  taskId: null, events: [], plan: null, toolCalls: [], approvals: [],
  summary: null, error: null, connected: false, running: false, canReconnect: false,
};

const approvalLabels = {
  pending: "需要审批",
  approved: "已批准",
  rejected: "已拒绝",
  auto_approved: "已自动批准",
};

export function applyEvent(state: TaskState, event: SSEEvent, timestamp: string): TaskState {
  // Several events can share a millisecond when a stream is replayed.
  const base = { id: String(state.events.length), timestamp };
  const append = (type: TimelineEvent["type"], agent: string, content: string, patch?: Partial<TaskState>) => ({
    ...state, ...patch, events: [...state.events, { ...base, type, agent, content }],
  });

  switch (event.type) {
    case "goal": {
      const goal = event.data;
      const label: Record<string, string> = {
        explore: "并行检查引用文件", analyze: "读取项目上下文", plan: "规划下一步", implement: "生成候选修改", review: "审查改动",
        verify: "核对验收命令", repair: "根据失败用例回修", stopped: "需要处理", done: "本轮结束",
      };
      return append("reflection", "目标", goal.reason || label[goal.phase] || goal.phase, { goal });
    }
    case "plan": {
      const count = event.data.steps?.length || 0;
      return append("plan", "规划者", `生成了 ${count} 个执行步骤`, {
        plan: { ...base, type: "plan", agent: "规划者", content: JSON.stringify(event.data) },
      });
    }
    case "tool_call": {
      const tool = event.data;
      const content = describeToolCall(tool) + (tool.success === false ? " ✗" : " ✓");
      return append("tool_call", tool.agent || "智能体", content, {
        toolCalls: [...state.toolCalls, tool],
      });
    }
    case "approval_required":
    case "approval_resolved": {
      const data = event.data;
      const status = data.status || "pending";
      if (!data.id || !Object.keys(approvalLabels).includes(status)) return state;
      const prev = state.approvals.find((a) => a.id === data.id);
      // The POST response and the SSE notification can arrive in either order.
      if (prev && (prev.status !== "pending" || status === "pending")) return state;
      const approval: ApprovalRequest = {
        id: data.id, status,
        tool: data.tool_name || data.tool || prev?.tool || "未知工具",
        risk: data.risk_level || data.risk || prev?.risk || "unknown",
        arguments: data.arguments || prev?.arguments || {},
        reason: data.reason || prev?.reason || "",
        decision_reason: data.decision_reason,
      };
      const approvals = prev
        ? state.approvals.map((a) => a.id === approval.id ? approval : a)
        : [...state.approvals, approval];
      return append("approval", "编排器", `${approval.decision_reason === "task cancelled" ? "审批已撤回" : approvalLabels[status]} · ${approval.tool}`, { approvals });
    }
    case "observation":
      return append("observation", "观察者", String(event.data.content || "").slice(0, 200));
    case "reflection":
      return append("reflection", "反思者", event.data.content);
    case "progress": {
      const { percent, message } = event.data;
      return append("reflection", "系统", typeof percent === "number" ? `[${percent}%] ${message}` : message);
    }
    case "summary": {
      const { changes, outcome } = event.data;
      const text = outcome === "degraded" ? "规则模式已返回结果" : "已收到回复";
      return append("summary", "总结者", text, { summary: changes, outcome });
    }
    case "error":
    case "done": {
      const data = event.data;
      const outcome = data.outcome || state.outcome;
      const end = { paused: data.status === "paused", connected: false, running: false, canReconnect: false, outcome };
      if (event.type === "error" || data.status === "failed" || outcome === "failed") {
        const error = data.message || data.error || "任务执行失败";
        return append("reflection", "系统", error, { ...end, error });
      }
      const text = end.paused ? "任务已暂停" : outcome === "partial" ? "保留了部分进展"
        : outcome === "degraded" ? "规则模式运行结束" : "任务完成";
      return append("summary", "系统", text, end);
    }
    default:
      return state;
  }
}
