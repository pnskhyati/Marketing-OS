# Nexora AI service (Python)

Stateless FastAPI service that owns the AI logic: Gemini/Vertex client, RAG retrieval, and lead
classification. The Node backend stays the system of record (auth, workspaces, storage) and calls
this service over HTTP.

## Rules
- **Stateless.** The service never reads Node's data files. Callers send already tenant-scoped data
  (chunks, lead text) in each request; `workspace_id` is accepted for logging only.
- **Authenticated.** Every `/v1/*` call needs header `X-AI-Service-Key` equal to `AI_SERVICE_KEY`.
  Without `AI_SERVICE_KEY` set the service refuses to start outside `AI_SERVICE_ENV=test`.
- **No fake success.** Model/credential problems return real HTTP errors (`503` unconfigured,
  `502` upstream failure), never a made-up answer.

## Run
    pip install -r requirements.txt
    AI_SERVICE_KEY=change-me uvicorn app.main:app --host 127.0.0.1 --port 4200

Node side: set `AI_SERVICE_URL=http://127.0.0.1:4200` and the same `AI_SERVICE_KEY`. When
`AI_SERVICE_URL` is unset, Node uses its built-in JS implementations (no behaviour change).

## Test
    python -m pytest
