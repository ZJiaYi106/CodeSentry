import React from "react";
import type { ApprovalRequest } from "../types";

interface Props {
  approvals: ApprovalRequest[];
  onResolve: (approvalId: string, action: "approve" | "reject") => void;
  disabled: boolean;
}

const RISK_CN: Record<string, string> = {
  high: "高风险",
  medium: "中风险",
  low: "低风险",
  unknown: "风险未知",
};

const ApprovalCard: React.FC<Props> = ({ approvals, onResolve, disabled }) => {
  const pending = approvals.filter((a) => a.status === "pending");
  const resolved = approvals.filter((a) => a.status !== "pending");

  if (approvals.length === 0) return null;

  return (
    <div className="approvals">
      <h3>{pending.length ? "待审批" : "审批记录"}</h3>

      {pending.length > 0 && (
        <div className="approval-pending">
          {pending.map((apr) => (
            <div key={apr.id} className="approval-item approval-pending-item">
              <div className="approval-header">
                <span className={`approval-risk ${apr.risk}`}>
                  [{RISK_CN[apr.risk] || apr.risk.toUpperCase()}]
                </span>
                <span className="approval-tool">{apr.tool}</span>
              </div>
              <p className="approval-reason">{apr.reason}</p>
              <pre className="approval-args">
                {JSON.stringify(apr.arguments, null, 2)}
              </pre>
              {apr.error && <div className="error-banner" role="alert">{apr.error}</div>}
              <div className="approval-actions">
                <button
                  className="btn-approve"
                  onClick={() => onResolve(apr.id, "approve")}
                  disabled={disabled || apr.submitting}
                >
                  批准
                </button>
                <button
                  className="btn-reject"
                  onClick={() => onResolve(apr.id, "reject")}
                  disabled={disabled || apr.submitting}
                >
                  拒绝
                </button>
                {apr.submitting && <span role="status">提交中…</span>}
              </div>
            </div>
          ))}
        </div>
      )}

      {resolved.length > 0 && (
        <div className="approval-resolved">
          {resolved.map((apr) => (
            <div key={apr.id} className={`approval-item approval-${apr.status}`}>
              <span className="approval-resolved-label" title={apr.decision_reason || undefined}>
                {apr.status === "rejected" ? "×" : "✓"}{" "}
                {apr.tool} — {apr.decision_reason === "task cancelled" ? "已撤回" : apr.status === "approved" ? "已批准" : apr.status === "rejected" ? "已拒绝" : "已自动批准"}
                {apr.decision_reason?.includes("timed out") && "（审批超时）"}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

export default ApprovalCard;
