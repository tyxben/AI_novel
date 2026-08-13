# Frontend Studio

This directory contains an isolated Next.js frontend shell for the AI Novel workspace.

## Scope

- Only frontend files live here.
- Existing Python backend codepaths are intentionally untouched.
- The app is structured around product workspaces instead of one large Gradio control page.

## Proposed routes

- `/` studio landing
- `/create` unified create launcher
- `/novel` and `/novel/[id]`
- `/video` and `/video/[id]`
- `/ppt` and `/ppt/[id]`
- `/projects`
- `/tasks`
- `/settings`

## API integration

The frontend is wired to the Python backend's HTTP API (`src/api/`) via `lib/api-client.ts` and `@tanstack/react-query` hooks in `lib/hooks.ts`. It covers projects, tasks, novels, videos, PPT and settings endpoints.

The base URL defaults to `http://localhost:8000`; set `NEXT_PUBLIC_API_BASE_URL` to override it. Per-user API keys are forwarded to the backend through the `X-Api-Keys` request header.

## Local development

```bash
cd frontend
npm install
npm run dev
```
