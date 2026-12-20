// CodeSentry Frontend Types

/** A single step in the task plan. */
export interface PlanStep {
  id: string;
  description: string;
  status: "pending" | "running" | "completed" | "failed";
  agent: string;
}

/** A tool call entry. */
export interface ToolCall {
  id?: string;
  tool: string;
  arguments?: Record<string, unknown>;
  data?: Record<string, unknown>;
  result?: string | null;
  risk?: "low" | "medium" | "high" | string;
  risk_level?: "low" | "medium" | "high" | string;
  success?: boolean;
  error?: string | null;
  status?: "pending" | "approved" | "rejected" | "completed" | "error" | string;
  duration_ms?: number;
  timestamp?: string;
  agent?: string;
}

/** An approval request sent to the frontend. */
export interface ApprovalRequest {
  id: string;
  tool: string;
  arguments: Record<string, unknown>;
  risk: "low" | "medium" | "high" | "unknown";
  reason: string;
  decision_reason?: string | null;
  status: "pending" | "approved" | "rejected" | "auto_approved";
  submitting?: boolean;
  error?: string;
}

export type ApprovalUpdate = Partial<ApprovalRequest> & {
  id: string;
  tool_name?: string;
  risk_level?: ApprovalRequest["risk"];
};

export type TaskOutcome = "success" | "degraded" | "partial" | "failed";

/** A timeline event for the agent activity log. */
export interface TimelineEvent {
  id: string;
  type: "plan" | "tool_call" | "observation" | "reflection" | "approval" | "summary";
  content: string;
  agent: string;
  timestamp: string;
}

export interface GoalState {
  phase: string;
  attempts: number;
  required: string[];
  missing: string[];
  verification: "passed" | "failed" | "blocked" | "unverified" | "not_applicable";
  reason: string;
  remaining: number;
}

/** SSE event types from the backend. */
export type SSEEvent =
  | { type: "ping"; data: { t: string } }
  | { type: "plan"; data: { steps: PlanStep[] } }
  | { type: "tool_call"; data: ToolCall }
  | { type: "approval_required" | "approval_resolved"; data: ApprovalUpdate }
  | { type: "observation"; data: { content: string; agent: string } }
  | { type: "reflection"; data: { content: string; agent: string } }
  | { type: "goal"; data: GoalState }
  | { type: "progress"; data: { message: string; percent?: number } }
  | { type: "summary"; data: { changes: string; outcome?: TaskOutcome } }
  | { type: "error" | "done"; data: {
    task_id?: string; status?: string; outcome?: TaskOutcome; message?: string; error?: string;
  } };

export type Account = { id: string; username: string };
export type Project = { id: string; name: string };
export type Provider = "openai" | "anthropic" | "hermes";
export type Effort = "auto" | "low" | "medium" | "high";
export type ModelCheck = {
  ok: true;
  checked_at: number;
  headers_ms: number;
  ttft_ms: number | null;
  latency_ms: number;
  tps: number | null;
  output_tokens: number;
  estimated: boolean;
  streamed: boolean;
} | {
  ok: false;
  checked_at: number;
  error: string;
};

export interface ModelDiscovery {
  models: string[];
  latency_ms: number;
  filtered: number;
  truncated: boolean;
}
export interface ModelProfile {
  id: string;
  provider: Provider;
  label: string;
  model: string;
  base_url: string;
  has_key: boolean;
  revision?: string;
  reasoning_effort: Effort;
  last_test: ModelCheck | null;
}
export type ModelCatalog = { models: ModelProfile[]; default_id: string | null };
export type Mode = "agent" | "ask" | "single";
export type Selection = { checks?: string[]; images?: string[]; mode: Mode; project_id: string; model_id: string; reasoning_effort?: Effort };
export interface TaskItem {
  task_id: string;
  image_count?: number;
  task: string;
  project_id: string;
  model_id: string | null;
  model_label: string;
  model_revision?: string;
  reasoning_effort: Effort;
  mode: Mode;
  followup_of: string | null;
  status: "running" | "failed" | "completed" | "paused";
  checks?: string[];
  verification?: GoalState["verification"];
  attempts?: number;
  outcome?: TaskOutcome;
  created_at: string;
}
export interface TaskDetail extends TaskItem {
  final_summary: string;
  outcome: TaskOutcome;
  error: string | null;
}
