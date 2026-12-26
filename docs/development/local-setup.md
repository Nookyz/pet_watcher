# Local setup (Windows, Docker Desktop)

## 1. Secrets

Create `.env` in the repository root (it must be ignored by Git). Generate each value:

```powershell
function New-Secret { $b = New-Object byte[] 24; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); ($b | ForEach-Object { $_.ToString('x2') }) -join '' }
"POSTGRES_PASSWORD=$(New-Secret)", "ADMIN_TOKEN=$(New-Secret)", "INTERNAL_TOKEN=$(New-Secret)" | Out-File .env -Encoding ascii
```

Use hex values only: the database password is placed into a URL.
`POSTGRES_PASSWORD` is applied only when the database volume is first created. To change it later:
`docker compose down -v` (this deletes the database).

## 2. Start

```powershell
docker compose up -d --build postgres backend mediamtx ingest
docker compose ps
```

Check: http://localhost:8000/api/v1/health returns `{"status":"ok"}`.

## 3. Register a camera and start the simulator

```powershell
$admin = "<ADMIN_TOKEN from .env>"
$r = Invoke-RestMethod -Method Post http://localhost:8000/api/v1/cameras `
  -Headers @{ Authorization = "Bearer $admin" } -ContentType 'application/json' `
  -Body '{"id":"sim-01","name":"Simulator"}'
$r.token
```

Add `SIM_CAMERA_TOKEN=<that token>` to `.env`, then:

```powershell
docker compose --profile sim up -d camera-sim
```

Open http://localhost:8889/sim-01. The token is shown once; to get a new one, delete the camera and register it again.

### Use a USB webcam

`ingest/tools/webcam.py` sends a webcam instead of the simulator. It runs on Windows, because containers do not see USB
cameras. Register a camera as above with `{"id":"webcam-01","name":"Webcam"}`, then from the repository root:

```powershell
python -m venv ingest\.venv
ingest\.venv\Scripts\python -m pip install -r ingest\requirements-webcam.txt
ingest\.venv\Scripts\python ingest\tools\webcam.py
```

Paste the camera token when asked, or set `CAMERA_TOKEN`. Stop with Ctrl+C. `--help` lists the options (webcam number,
size, FPS, exposure). Close other programs that use the webcam first.

Automatic exposure slows a webcam down in poor light, so the script fixes it: `--exposure -5` (1/32 s) and `--gain 128`
by default. Commands for different times of day (starting points, adjust them to the room):

```powershell
# Bright day, the picture is too light
ingest\.venv\Scripts\python ingest\tools\webcam.py --exposure -6 --gain 64

# Normal light: the defaults, 30 FPS
ingest\.venv\Scripts\python ingest\tools\webcam.py

# Evening, lamps on: brighter, more noise
ingest\.venv\Scripts\python ingest\tools\webcam.py --gain 200 --gamma 1.5

# Night, weak light: the webcam chooses the settings, the frame rate drops to about 15 FPS
ingest\.venv\Scripts\python ingest\tools\webcam.py --exposure auto --gain auto
```

Noise can cause false motion events: if there are many, lower the gain or add light. In complete darkness an ordinary
webcam sees nothing. For a webcam that does not accept these settings use `--exposure auto --gain auto`.

## 4. Backend tests

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
ruff check .
pytest
```

Required keys for `.env.example`: `POSTGRES_PASSWORD`, `ADMIN_TOKEN`, `INTERNAL_TOKEN`, `SIM_CAMERA_TOKEN` (all empty).

## 5. Pitfalls

- Docker Compose prefers a variable already set in the shell over the same variable in `.env`. After editing `.env`, open
  a new terminal and recreate the containers (`docker compose up -d --force-recreate <service>`).
- Read a token from `.env` in PowerShell with `.Split('=', 2)[1]`, so a `=` inside the value is kept.
- A shell variable such as `$admin` is empty in a new terminal window. Read it again before calling the API.
