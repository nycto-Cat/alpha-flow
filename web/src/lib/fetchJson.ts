/** Fetch JSON with timeout and optional retries. */

export class FetchTimeoutError extends Error {
  constructor(message = "请求超时") {
    super(message);
    this.name = "FetchTimeoutError";
  }
}

export async function fetchJson<T>(
  input: RequestInfo | URL,
  init?: RequestInit & { timeoutMs?: number; retries?: number },
): Promise<T> {
  const timeoutMs = init?.timeoutMs ?? 10_000;
  const retries = init?.retries ?? 0;
  let lastError: unknown;

  for (let attempt = 0; attempt <= retries; attempt += 1) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), timeoutMs);
    try {
      const { timeoutMs: _t, retries: _r, ...rest } = init ?? {};
      const res = await fetch(input, { ...rest, signal: controller.signal });
      if (!res.ok) {
        const text = await res.text();
        throw new Error(text || `HTTP ${res.status}`);
      }
      return (await res.json()) as T;
    } catch (e) {
      lastError = e;
      if (attempt < retries) {
        await new Promise((r) => window.setTimeout(r, 500 * (attempt + 1)));
        continue;
      }
      if (e instanceof DOMException && e.name === "AbortError") {
        throw new FetchTimeoutError();
      }
      throw e;
    } finally {
      window.clearTimeout(timer);
    }
  }
  throw lastError;
}
