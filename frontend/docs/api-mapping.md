# API Mapping

This frontend consumes the HTTP API exposed by the Python backend (`src/api/`); the mapping below reflects the endpoints it calls.

## Shared surfaces

### Project Center

- `GET /api/projects`
  - Returns cross-product project summaries for novel, video and PPT.

### Task Center

- `GET /api/tasks`
  - Returns queue items from the existing task system.
- `POST /api/tasks/:id/cancel`
- `DELETE /api/tasks/:id`

## Novel workspace

- `POST /api/novels`
- `GET /api/novels/:id`
- `POST /api/novels/:id/generate`
- `POST /api/novels/:id/polish`
- `POST /api/novels/:id/feedback/analyze`
- `POST /api/novels/:id/feedback/apply`
- `POST /api/novels/:id/edit`
- `GET /api/novels/:id/export`

## Video workspace

- `POST /api/videos`
- `GET /api/videos/:id`
- `POST /api/videos/:id/generate`

## PPT workspace

- `POST /api/ppt`
- `GET /api/ppt/:id`
- `POST /api/ppt/:id/generate`
- `GET /api/ppt/:id/export`

## Integration note

The current frontend talks to the backend through `frontend/lib/api-client.ts` (base URL defaults to `http://localhost:8000`, overridable via `NEXT_PUBLIC_API_BASE_URL`) with `@tanstack/react-query` hooks in `frontend/lib/hooks.ts`. The old `frontend/lib/mock-data.ts` mocks have been removed.
