"""Stands in for the ESP32: sends a USB webcam to ingest using the device protocol.

Runs on the host, not in Docker: containers on Windows do not see the webcam.
Setup and usage: docs/development/local-setup.md.
The camera token comes from CAMERA_TOKEN; without it the script asks for the token.
"""

import argparse
import asyncio
import getpass
import os
import sys

import cv2
import numpy as np
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake

MAX_FRAME_BYTES = 1024 * 1024
RECONNECT_MAX = 30
MAX_READ_FAILURES = 30
STATS_INTERVAL = 10


class WebcamError(Exception):
    """The webcam cannot be used; reconnecting to ingest would not help."""


def frame_size(value: str) -> tuple[int, int]:
    try:
        width, height = (int(part) for part in value.split("x"))
    except ValueError:
        raise argparse.ArgumentTypeError("expected WIDTHxHEIGHT") from None
    if width <= 0 or height <= 0 or width % 2 or height % 2:
        raise argparse.ArgumentTypeError("width and height must be positive and even")
    return width, height


def auto_or_int(value: str) -> int | None:
    """Return None for "auto": the setting of the webcam is left alone."""
    return None if value == "auto" else int(value)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Send a webcam to PetWatcher ingest")
    parser.add_argument("--camera-id", default="webcam-01")
    parser.add_argument("--url", default="ws://localhost:8765", help="ingest address")
    parser.add_argument("--device", type=int, default=0, help="webcam number")
    parser.add_argument("--size", type=frame_size, default=(640, 480))
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--quality", type=int, default=80, help="JPEG quality, 1-100")
    parser.add_argument(
        "--exposure",
        type=auto_or_int,
        default=-5,
        help="fixed exposure of 2^N seconds, from -13 to -1 (Windows); default: -5, 1/32 s; "
        "auto lowers the frame rate in poor light",
    )
    parser.add_argument(
        "--gain",
        type=auto_or_int,
        default=128,
        help="webcam signal gain, usually 0-255: brighter but noisier; default: 128; "
        "auto leaves it to the webcam",
    )
    parser.add_argument(
        "--gamma",
        type=float,
        default=1.0,
        help="brighten dark areas in software, 1.0-3.0; default: 1.0, no change",
    )
    args = parser.parse_args()
    if args.fps <= 0 or not 1 <= args.quality <= 100:
        parser.error("--fps must be positive and --quality must be from 1 to 100")
    if args.exposure is not None and not -13 <= args.exposure <= -1:
        parser.error("--exposure must be from -13 to -1 or auto")
    if args.gain is not None and args.gain < 0:
        parser.error("--gain must not be negative")
    if not 1 <= args.gamma <= 3:
        parser.error("--gamma must be from 1.0 to 3.0")
    return args


def open_webcam(device: int, size: tuple[int, int], fps: int) -> cv2.VideoCapture:
    backend = cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY
    capture = cv2.VideoCapture(device, backend)
    # Without MJPG many USB webcams are limited to a few frames per second.
    capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter.fourcc(*"MJPG"))
    capture.set(cv2.CAP_PROP_FRAME_WIDTH, size[0])
    capture.set(cv2.CAP_PROP_FRAME_HEIGHT, size[1])
    capture.set(cv2.CAP_PROP_FPS, fps)
    if not capture.isOpened():
        capture.release()
        raise WebcamError(
            f"cannot open webcam {device}: is it plugged in and not used by another program?"
        )
    return capture


def set_exposure(capture: cv2.VideoCapture, exposure: int) -> None:
    if not capture.set(cv2.CAP_PROP_EXPOSURE, exposure):
        raise WebcamError("the webcam does not accept this: use --exposure auto")
    print(f"exposure {capture.get(cv2.CAP_PROP_EXPOSURE):.0f}", flush=True)


def set_gain(capture: cv2.VideoCapture, gain: int) -> float:
    """Set the gain and return the previous one, to restore it on exit."""
    previous = capture.get(cv2.CAP_PROP_GAIN)
    if not capture.set(cv2.CAP_PROP_GAIN, gain):
        raise WebcamError("the webcam does not accept this: use --gain auto")
    print(f"gain {previous:.0f} -> {capture.get(cv2.CAP_PROP_GAIN):.0f}", flush=True)
    return previous


def gamma_table(gamma: float) -> np.ndarray | None:
    if gamma == 1:
        return None
    levels = np.arange(256) / 255
    return np.rint(255 * levels ** (1 / gamma)).astype(np.uint8)


def encode(
    frame: np.ndarray, size: tuple[int, int], quality: int, table: np.ndarray | None
) -> bytes:
    # The webcam may ignore the requested size, the protocol needs a constant one.
    if (frame.shape[1], frame.shape[0]) != size:
        frame = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
    if table is not None:
        frame = cv2.LUT(frame, table)
    ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise WebcamError("cannot encode a frame")
    data = jpeg.tobytes()
    if len(data) > MAX_FRAME_BYTES:
        raise WebcamError("a frame is over 1 MiB: lower --size or --quality")
    return data


async def stream(
    ws: ClientConnection, capture: cv2.VideoCapture, args: argparse.Namespace
) -> None:
    loop = asyncio.get_running_loop()
    period = 1 / args.fps
    table = gamma_table(args.gamma)
    next_frame = stats_start = loop.time()
    failures = sent = 0
    while True:
        # Every frame is read, even those not sent, so that the driver queue stays empty.
        ok, frame = await asyncio.to_thread(capture.read)
        if not ok:
            failures += 1
            if failures >= MAX_READ_FAILURES:
                raise WebcamError("the webcam stopped sending frames")
            await asyncio.sleep(0.1)
            continue
        failures = 0
        now = loop.time()
        # Half a period of tolerance: a frame that comes slightly early must not be lost.
        if now < next_frame - period / 2:
            continue
        next_frame = max(next_frame + period, now)
        jpeg = await asyncio.to_thread(encode, frame, args.size, args.quality, table)
        await ws.send(jpeg)
        sent += 1
        if now - stats_start >= STATS_INTERVAL:
            print(f"sending {sent / (now - stats_start):.1f} FPS", flush=True)
            stats_start, sent = now, 0


async def run(args: argparse.Namespace, token: str) -> None:
    url = f"{args.url.rstrip('/')}/ws/device/{args.camera_id}"
    capture = open_webcam(args.device, args.size, args.fps)
    previous_gain = None
    delay = 1
    try:
        if args.exposure is not None:
            set_exposure(capture, args.exposure)
        if args.gain is not None:
            previous_gain = set_gain(capture, args.gain)
        while True:
            started = asyncio.get_running_loop().time()
            try:
                async with connect(
                    url, additional_headers={"Authorization": f"Bearer {token}"}
                ) as ws:
                    print(f"connected to {url}", flush=True)
                    await stream(ws, capture, args)
            except ConnectionClosed as error:
                code = error.rcvd.code if error.rcvd else None
                reason = error.rcvd.reason if error.rcvd else "connection lost"
                if code == 1012:
                    raise SystemExit(
                        "Replaced by another connection with this camera id"
                    ) from None
                print(f"closed by ingest: {code} {reason}", flush=True)
                if code == 1008:
                    print("Check the camera id, the token and the Backend", flush=True)
            except (OSError, InvalidHandshake) as error:
                print(f"cannot connect: {error}", flush=True)
            if asyncio.get_running_loop().time() - started > RECONNECT_MAX:
                delay = 1
            print(f"reconnecting in {delay} s", flush=True)
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX)
    finally:
        # The webcam may remember the settings and give them to other programs.
        if previous_gain is not None:
            capture.set(cv2.CAP_PROP_GAIN, previous_gain)
        if args.exposure is not None:
            capture.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)
        capture.release()


def main() -> None:
    args = parse_args()
    token = os.environ.get("CAMERA_TOKEN") or getpass.getpass("Camera token: ")
    if not token.strip():
        raise SystemExit("The camera token is empty")
    try:
        asyncio.run(run(args, token.strip()))
    except WebcamError as error:
        raise SystemExit(f"Webcam error: {error}") from None
    except KeyboardInterrupt:
        print("stopped")


if __name__ == "__main__":
    main()
