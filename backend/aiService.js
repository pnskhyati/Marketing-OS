/**
 * HTTP client for the Python AI service (ai-service/).
 *
 * Opt-in: when AI_SERVICE_URL is unset, `enabled()` is false and callers keep using the built-in
 * JS implementations. When set, callers delegate. Failures are real errors (never a fake answer):
 * `err.status` carries the HTTP status (503 = service/credentials not configured, 502 = upstream
 * model failure, 0 = service unreachable).
 */
const BASE = (process.env.AI_SERVICE_URL || '').replace(/\/+$/, '');
const KEY = process.env.AI_SERVICE_KEY || '';
const DEFAULT_TIMEOUT_MS = Number(process.env.AI_SERVICE_TIMEOUT_MS || 120_000);

class AiServiceError extends Error {
  constructor(message, status) {
    super(message);
    this.name = 'AiServiceError';
    this.status = status;
  }
}

const enabled = () => Boolean(BASE);

async function post(path, body, { timeoutMs = DEFAULT_TIMEOUT_MS, workspaceId } = {}) {
  if (!enabled()) throw new AiServiceError('AI service is not configured (AI_SERVICE_URL)', 503);
  if (!KEY) throw new AiServiceError('AI_SERVICE_KEY is not set', 503);
  let res;
  try {
    res = await fetch(`${BASE}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-AI-Service-Key': KEY },
      body: JSON.stringify({ ...body, ...(workspaceId ? { workspace_id: workspaceId } : {}) }),
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch (err) {
    throw new AiServiceError(`AI service unreachable: ${err.message}`, 0);
  }
  const json = await res.json().catch(() => ({}));
  if (!res.ok) throw new AiServiceError(json.detail || json.error || `AI service error (${res.status})`, res.status);
  return json;
}

module.exports = { enabled, post, AiServiceError };
