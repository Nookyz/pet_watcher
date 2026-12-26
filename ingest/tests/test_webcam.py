import argparse
import asyncio
import sys
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from tools import webcam

SIZE = (64, 48)


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def time(self):
        return self.now


class FakeCapture:
    """A webcam: each read takes the next interval of the clock, then reading fails."""

    def __init__(self, clock=None, intervals=(), accepts=True):
        self.clock = clock
        self.intervals = list(intervals)
        self.accepts = accepts
        self.values = {cv2.CAP_PROP_GAIN: 64}
        self.released = False

    def read(self):
        if not self.intervals:
            return False, None
        self.clock.now += self.intervals.pop(0)
        return True, np.zeros((SIZE[1], SIZE[0], 3), np.uint8)

    def get(self, prop):
        return self.values.get(prop, 0)

    def set(self, prop, value):
        if self.accepts:
            self.values[prop] = value
        return self.accepts

    def release(self):
        self.released = True


class FakeSocket:
    def __init__(self):
        self.sent = []

    async def send(self, data):
        self.sent.append(data)


def options(**changes):
    values = {
        "camera_id": "cam-01",
        "url": "ws://ingest/",
        "device": 0,
        "size": SIZE,
        "fps": 30,
        "quality": 80,
        "exposure": -5,
        "gain": 128,
        "gamma": 1.0,
    }
    return SimpleNamespace(**(values | changes))


def parse(monkeypatch, *arguments):
    monkeypatch.setattr(sys, "argv", ["webcam.py", *arguments])
    return webcam.parse_args()


def test_default_options(monkeypatch):
    args = parse(monkeypatch)
    assert (args.size, args.fps, args.exposure, args.gain) == ((640, 480), 30, -5, 128)


def test_auto_leaves_the_webcam_settings_alone(monkeypatch):
    args = parse(monkeypatch, "--exposure", "auto", "--gain", "auto")
    assert args.exposure is None
    assert args.gain is None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("--fps", "0"),
        ("--quality", "101"),
        ("--exposure", "0"),
        ("--exposure", "-14"),
        ("--gain", "-1"),
        ("--gain", "high"),
        ("--gamma", "0.5"),
        ("--gamma", "nan"),
        ("--size", "640"),
    ],
)
def test_bad_options_are_rejected(name, value, monkeypatch):
    with pytest.raises(SystemExit):
        parse(monkeypatch, name, value)


@pytest.mark.parametrize("value", ["641x480", "0x480", "-2x480", "axb", "1x2x3"])
def test_bad_frame_size(value):
    with pytest.raises(argparse.ArgumentTypeError):
        webcam.frame_size(value)


def test_encoded_frame_has_the_requested_size():
    data = webcam.encode(np.zeros((100, 200, 3), np.uint8), SIZE, 80, None)
    assert data.startswith(b"\xff\xd8")
    picture = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    assert picture.shape == (SIZE[1], SIZE[0], 3)


def test_too_large_frame_is_an_error(monkeypatch):
    monkeypatch.setattr(webcam, "MAX_FRAME_BYTES", 10)
    with pytest.raises(webcam.WebcamError):
        webcam.encode(np.zeros((48, 64, 3), np.uint8), SIZE, 80, None)


def test_gamma_brightens_only_the_middle():
    table = webcam.gamma_table(1.5)
    assert (table[0], table[255]) == (0, 255)
    assert table[60] > 60
    assert webcam.gamma_table(1.0) is None


@pytest.mark.parametrize(
    ("intervals", "expected"),
    [
        ([0.030, 0.037] * 30, 60),  # 30 FPS with jitter: nothing is lost
        ([0.010, 0.010, 0.080] * 20, 60),  # 30 FPS in bursts: nothing is lost
        ([1 / 60] * 60, 30),  # 60 FPS: every second frame
        ([1 / 15] * 30, 30),  # 15 FPS: everything is sent
    ],
)
def test_frame_rate(intervals, expected, monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(webcam.asyncio, "get_running_loop", lambda: clock)
    monkeypatch.setattr(webcam, "MAX_READ_FAILURES", 1)
    ws = FakeSocket()
    with pytest.raises(webcam.WebcamError):
        asyncio.run(webcam.stream(ws, FakeCapture(clock, intervals), options()))
    assert abs(len(ws.sent) - expected) <= 1


def closed(code):
    return ConnectionClosedError(Close(code, ""), None)


@pytest.fixture
def connection(monkeypatch):
    """Replace the network: `errors` are raised by successive connections."""
    state = SimpleNamespace(errors=[], urls=[], headers=[], delays=[])
    capture = FakeCapture()
    state.capture = capture

    class Connect:
        def __init__(self, url, additional_headers):
            state.urls.append(url)
            state.headers.append(additional_headers)

        async def __aenter__(self):
            raise state.errors.pop(0)

        async def __aexit__(self, *_):
            return False

    async def sleep(delay):
        state.delays.append(delay)

    monkeypatch.setattr(webcam, "connect", Connect)
    monkeypatch.setattr(webcam, "open_webcam", lambda *_: capture)
    monkeypatch.setattr(webcam.asyncio, "sleep", sleep)
    return state


def test_reconnects_with_growing_delay(connection):
    connection.errors = [OSError()] * 3 + [closed(1008)] * 4 + [closed(1012)]
    with pytest.raises(SystemExit):
        asyncio.run(webcam.run(options(), "secret"))
    assert connection.delays == [1, 2, 4, 8, 16, 30, 30]
    assert connection.urls[0] == "ws://ingest/ws/device/cam-01"
    assert connection.headers[0] == {"Authorization": "Bearer secret"}


def test_webcam_settings_are_restored_on_exit(connection):
    connection.errors = [closed(1012)]
    with pytest.raises(SystemExit):
        asyncio.run(webcam.run(options(), "secret"))
    values = connection.capture.values
    assert values[cv2.CAP_PROP_EXPOSURE] == -5
    assert values[cv2.CAP_PROP_AUTO_EXPOSURE] == 1
    assert values[cv2.CAP_PROP_GAIN] == 64
    assert connection.capture.released


def test_auto_does_not_change_the_webcam(connection):
    connection.errors = [closed(1012)]
    with pytest.raises(SystemExit):
        asyncio.run(webcam.run(options(exposure=None, gain=None), "secret"))
    assert connection.capture.values == {cv2.CAP_PROP_GAIN: 64}


def test_webcam_is_released_when_it_rejects_the_settings(connection):
    connection.capture.accepts = False
    with pytest.raises(webcam.WebcamError):
        asyncio.run(webcam.run(options(), "secret"))
    assert connection.capture.released
