export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}
let accountId: string | null = null;
export function setAccountId(value: string | null) { accountId = value; }
export async function request<T = any>(method: 'GET' | 'POST', path: string, body?: unknown, timeoutMs?: number): Promise<T> {
  const controller = timeoutMs ? new AbortController() : undefined;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : undefined;
  try {
    const response = await fetch(path, { method, signal: controller?.signal, credentials: 'same-origin', cache: 'no-store', headers: { ...(accountId ? {'X-Account-Id':accountId} : {}), ...(method === 'POST' ? {'Content-Type':'application/json'} : {}) }, ...(method === 'POST' ? { body: JSON.stringify(body ?? {}) } : {}) });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new ApiError(response.status, typeof data.error === 'string' ? data.error : 'Something went wrong. Try again.');
    return data as T;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new ApiError(0, controller?.signal.aborted ? 'The request took too long. Try again.' : 'Cannot reach HUSH. Check your connection and try again.');
  } finally { if (timer !== undefined) clearTimeout(timer); }
}
