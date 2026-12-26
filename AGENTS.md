# AGENTS.md - PetWatcher

Pet monitoring monorepo: ESP32-S3 camera, video streaming, motion detection, event history, web UI.
Talk to the user in Russian. Write code, comments, commits and docs in English.

## Component rules

Before changing a component, follow its file in `.claude/rules/`: `firmware.md`, `backend.md`, `ai-worker.md`,
`frontend.md`, `ingest.md`, and `testing.md` for tests. Claude Code loads them automatically by path; other agents must
open them.

## Architecture

```text
ESP32-S3 --JPEG/WebSocket--> ingest --H.264/RTSP--> MediaMTX --WebRTC--> Frontend
                                                       +--RTSP--> AI worker --events--> Backend
Backend <--REST--> Frontend ;  Backend <--> PostgreSQL ;  ingest --device auth--> Backend
```

- Video never passes through the Backend. Video, device control and events are separate channels.
- Components interact only through documented contracts: `docs/architecture/device-protocol.md` (device video),
  `docs/api/backend-v1.md` (REST). Never invent endpoints or fields. A contract change updates docs, all sides and
  tests together.
- No Redis, GStreamer or new services without a demonstrated need.
- Deployment: `docker-compose.yml`, `infrastructure/`, Nginx config in `frontend/nginx.conf`.

## State

Update when it changes. Always say which level a claim has: built, host-tested, run in Docker, or verified on hardware.

- Run in Docker: simulator -> ingest -> MediaMTX -> browser, Backend (cameras, device auth, events), Frontend,
  AI worker (motion).
- Firmware: host-tested logic and a successful ESP32-S3 build. Nothing is verified on hardware, there is no board yet.
- Run in Docker with PostgreSQL and checked in a browser: events in the Frontend, camera status (online, last seen),
  pets (name, photo, the name in `cat` events when there is exactly one pet), Analytics.
- Retention of events (`EVENT_RETENTION_DAYS`, default 90) and snapshots (`SNAPSHOT_RETENTION_DAYS`, default 7): run in
  Docker with PostgreSQL.
- Cat detection (`cat` events, RF-DETR Nano): run in Docker with videos of cats played by the simulator, one of them of
  the owner's cat. Never tried on a home camera.
- USB webcam instead of the ESP32 (`ingest/tools/webcam.py` on the host): video and `motion` events run through the
  Docker stack at 30 FPS. No `cat` event from it yet.
- Missing: recognizing which cat it is, users, WebSocket updates, device
  registration/command channel, firmware camera driver and networking.
- Planned, in this order, only after the system was checked with a real camera:
  1. Access from outside the home through Tailscale. Everything keeps running on the home computer, nothing is opened to
     the internet. Stream URLs must stop pointing to `localhost`.
  2. Telegram notifications with a snapshot when a cat is seen.

## Security

- Configuration comes from environment variables; keep `.env.example` current. Never commit or log secrets or tokens.
- Validate all external input.
- Tokens: camera token (per camera, only its SHA-256 is stored, shown once), `ADMIN_TOKEN` (management, temporary until
  users exist), `INTERNAL_TOKEN` (service to service only, never for devices or the browser).
- Nginx must keep `/api/v1/internal/` blocked.
- Local development only: no TLS, admin token in localStorage, MediaMTX without authentication, ports on 127.0.0.1,
  `localhost` stream URLs. Fix all of this before any access from outside the LAN.

## Workflow

1. Read the relevant docs and code first. Do not duplicate modules or create directories for unimplemented features.
2. For a new subsystem define responsibilities, interfaces and failure cases before coding. Record cross-component
   decisions in `docs/architecture/decisions/`.
3. Change only what the task needs. State file paths from the repository root.
4. Run the relevant checks. Never claim that unexecuted tests pass or that simulated behavior works on hardware.
5. Report changed files, checks run, limitations and remaining work.

## Checks

| Component | Run in | Commands |
|---|---|---|
| backend, ai-worker, ingest | component directory, its own `.venv` | `pytest`, `ruff check .`, `black --check .` |
| frontend | `frontend` | `npm test`, `npm run typecheck`, `npm run build`, `npm run format:check` |
| firmware | root | `pio test -d firmware -e native`, `pio run -d firmware -e esp32-s3` |

Format everything: `scripts/format.ps1`. Running the stack, the simulator and Docker pitfalls:
`docs/development/local-setup.md`.

## Commits

Conventional Commits, `type(scope): subject`: English, imperative, lowercase, no period, up to 72 characters. One logical
change per commit; an optional body explains why.
Types: feat, fix, docs, refactor, test, build, chore, ci, perf.
Scopes: firmware, ingest, backend, ai-worker, frontend, infra (optional for docs).
Never commit `.env` or generated files.
