import type { Account } from "../types";

const configured = (import.meta.env.VITE_API_BASE_URL || "http://localhost:8000").replace(/\/+$/, "");
function resolveApi() {
  // A Strict cookie needs the same site. Keep a local UI and API on the same loopback alias.
  if (typeof window === "undefined" || !/^https?:/.test(configured)) return configured;
  const url = new URL(configured);
  if (["localhost", "127.0.0.1"].includes(url.hostname)
    && ["localhost", "127.0.0.1"].includes(window.location.hostname)) {
    url.hostname = window.location.hostname;
  }
  return url.toString().replace(/\/+$/, "");
}
export const API_BASE = resolveApi();
let account = "";
export function identify(user: Account | null) { account = user?.id || ""; }

export function options(signal?: AbortSignal, authenticated = true): RequestInit {
  const headers: Record<string, string> = { "X-CodeSentry": "1" };
  if (authenticated && account) headers["X-CodeSentry-Account"] = account;
  return { signal, credentials: "include", cache: "no-store", headers };
}

export class ApiError extends Error {
  constructor(message: string, public status: number) { super(message); }
}

export const errorText = (err: unknown) =>
  err instanceof TypeError ? "无法连接服务，请检查网络或后端状态" :
  err instanceof Error ? err.message : "请求失败，请稍后再试";

export async function requireOk(response: Response, expected = account): Promise<void> {
  if (response.ok) return;
  const body = await response.json().catch(() => null);
  const detail = body?.detail;
  const reason = Array.isArray(detail)
    ? detail.map((issue) => issue.msg).filter(Boolean).join("，")
    : detail || body?.message;
  if (response.status === 401 && expected && expected === account && typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent("codesentry:expired"));
  }
  throw new ApiError(reason || "请求失败（HTTP " + response.status + "）", response.status);
}

export async function request<T>(
  path: string, method = "GET", body?: unknown, signal?: AbortSignal, anonymous = false,
): Promise<T> {
  const expected = anonymous ? "" : account;
  const init = options(signal, !anonymous);
  if (body !== undefined) {
    init.headers = { ...init.headers, "Content-Type": "application/json" };
    init.body = JSON.stringify(body);
  }
  const response = await fetch(API_BASE + path, { ...init, method });
  await requireOk(response, expected);
  return response.json() as Promise<T>;
}

export function api<T>(path: string, method = "GET", body?: unknown, signal?: AbortSignal) {
  return request<T>("/api/v1" + path, method, body, signal);
}

export function post<T>(path: string, payload: object, signal: AbortSignal) {
  return request<T>(path, "POST", payload, signal);
}
