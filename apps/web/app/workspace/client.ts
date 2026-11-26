import type { Trace } from "./contracts";

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

export function makeClient(token: () => Promise<string | null>) {
  async function request(path: string, init?: RequestInit) {
    const headers = new Headers(init?.headers);
    const key = await token();
    if (key) headers.set("Authorization", `Bearer ${key}`);
    const response = await fetch(path, { ...init, headers, cache: "no-store" });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new ApiError(response.status, error.message ?? `Request failed (${response.status}).`);
    }
    return response;
  }

  async function data<T>(path: string, init?: RequestInit): Promise<T> {
    const response = await request(path, init);
    return response.status === 204 ? undefined as T : response.json();
  }

  async function stream(path: string, cursor: number, onEvent: (item: Trace) => void, signal: AbortSignal) {
    const response = await request(path, {
      headers: { Accept: "text/event-stream", "Last-Event-ID": String(cursor) }, signal,
    });
    const reader = response.body?.getReader();
    if (!reader) return;
    const decoder = new TextDecoder();
    let buffered = "";
    try {
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) break;
        buffered += decoder.decode(chunk.value, { stream: true });
        let stop = buffered.indexOf("\n\n");
        while (stop >= 0) {
          const line = buffered.slice(0, stop).split("\n").find(part => part.startsWith("data: "));
          if (line) onEvent(JSON.parse(line.slice(6)) as Trace);
          buffered = buffered.slice(stop + 2);
          stop = buffered.indexOf("\n\n");
        }
      }
    } finally {
      reader.releaseLock();
    }
  }
  return { data, request, stream };
}
export type Client = ReturnType<typeof makeClient>;

export function json(method: string, body: object, idempotent = false): RequestInit {
  return {
    method, body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", ...(idempotent ? { "Idempotency-Key": crypto.randomUUID() } : {}) },
  };
}
