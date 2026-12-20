import type { SSEEvent } from "../types";

// Keep the current line and the current event across reads. A transport chunk
// may end inside a UTF-8 character, the CRLF delimiter, or a multiline payload.
export async function* readSSE(
  stream: ReadableStream<Uint8Array>,
  signal: AbortSignal,
  onActivity: () => void,
): AsyncGenerator<SSEEvent> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  const seen = new Set<string>();
  let partial = "";
  let afterCR = false;
  let type = "";
  let id = "";
  let data: string[] = [];

  const cancel = () => { void reader.cancel().catch(() => {}); };
  signal.addEventListener("abort", cancel);
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (done || signal.aborted) break;
      onActivity();
      let chunk = decoder.decode(value, { stream: true });
      if (afterCR && chunk.startsWith("\n")) chunk = chunk.slice(1);
      afterCR = chunk.endsWith("\r");
      const lines = chunk.split(/\r\n|\r|\n/);
      lines[0] = partial + lines[0];
      partial = lines.pop()!;
      for (const line of lines) {
        if (line === "") {
          if (data.length && type && type !== "ping" && (!id || !seen.has(id))) {
            const payload = JSON.parse(data.join("\n"));
            if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
              throw new Error("任务事件格式不正确");
            }
            if (id) seen.add(id);
            yield { type, data: payload } as SSEEvent;
          }
          type = id = "";
          data = [];
          continue;
        }
        if (line.startsWith(":")) continue;
        const colon = line.indexOf(":");
        const field = colon === -1 ? line : line.slice(0, colon);
        const value = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
        if (field === "event") type = value;
        if (field === "data") data.push(value);
        if (field === "id" && !value.includes("\0")) id = value;
      }
    }
  } finally {
    signal.removeEventListener("abort", cancel);
    cancel();
    reader.releaseLock();
  }
}
