---
paths:
  - "ingest/**"
  - "infrastructure/mediamtx/**"
  - "docs/architecture/device-protocol.md"
---

# Ingest

Python, websockets, FFmpeg: receives JPEG over WebSocket, encodes H.264, publishes to MediaMTX over RTSP.
Contract: `docs/architecture/device-protocol.md`; a change there also affects the firmware and `tools/camera_sim.py`.

- PEP 8, type hints.
- Fail closed: if Backend device auth is unavailable, reject the camera.
- Every 10 s report the cameras that sent frames to the Backend (`docs/architecture/decisions/0001-camera-status.md`). A
  failed report must never affect video.
- When the encoder is slow, drop the oldest frames; never let a queue grow.
- `tests/` replaces the sockets, FFmpeg, the Backend and the webcam with fakes. Also check changes of the video path with
  the simulator and say so in the report.
