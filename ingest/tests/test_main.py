import asyncio
import io
import json
import urllib.error
from types import SimpleNamespace

import pytest
from websockets.exceptions import ConnectionClosedError

from app import main

JPEG = b"\xff\xd8 picture \xff\xd9"
PATH = "/ws/device/cam-01"


class FakeSocket:
    """A device connection: gives the queued messages, then waits until it is closed."""

    def __init__(self, *messages, path=PATH, authorization="Bearer secret"):
        self.request = SimpleNamespace(path=path, headers={})
        if authorization is not None:
            self.request.headers["Authorization"] = authorization
        self.incoming = asyncio.Queue()
        for message in messages:
            self.incoming.put_nowait(message)
        self.close_code = None

    async def recv(self):
        message = await self.incoming.get()
        if message is None:
            raise ConnectionClosedError(None, None)
        return message

    def disconnect(self):
        self.incoming.put_nowait(None)

    async def close(self, code, reason=""):
        self.close_code = code
        self.disconnect()


class FakeEncoder:
    def __init__(self, error=None):
        self.stdin = self
        self.error = error
        self.frames = asyncio.Queue()
        self.returncode = None

    def write(self, data):
        self.frames.put_nowait(data)

    async def drain(self):
        if self.error:
            raise self.error

    def kill(self):
        self.returncode = -9

    async def wait(self):
        return self.returncode


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    monkeypatch.setattr(main, "active", {})
    monkeypatch.setattr(main, "seen", set())


@pytest.fixture
def encoders(monkeypatch):
    """Replace FFmpeg; return the list of started encoders."""
    started = []

    async def start(*command, stdin):
        encoder = FakeEncoder()
        encoder.command = command
        started.append(encoder)
        return encoder

    monkeypatch.setattr(main.asyncio, "create_subprocess_exec", start)
    return started


@pytest.fixture
def accept(monkeypatch):
    """Replace the Backend check; return the list of checked cameras."""
    checked = []

    def verify(camera_id, token):
        checked.append((camera_id, token))
        return token == "secret"

    monkeypatch.setattr(main, "verify_with_backend", verify)
    return checked


def run(coroutine):
    async def limited():
        return await asyncio.wait_for(coroutine, 5)

    return asyncio.run(limited())


@pytest.mark.parametrize(
    "options",
    [
        {"path": "/"},
        {"path": "/ws/device/"},
        {"path": "/ws/device/UPPER"},
        {"path": "/ws/device/../cam-01"},
        {"path": "/ws/device/" + "a" * 33},
        {"path": PATH + "/extra"},
        {"authorization": None},
        {"authorization": "Bearer "},
        {"authorization": "Basic secret"},
    ],
)
def test_bad_request_is_rejected_without_asking_the_backend(options, accept, encoders):
    async def scenario():
        ws = FakeSocket(JPEG, **options)
        await main.handle(ws)
        assert ws.close_code == 1008

    run(scenario())
    assert accept == []
    assert encoders == []


def test_wrong_token_is_rejected(accept, encoders):
    async def scenario():
        ws = FakeSocket(JPEG, authorization="Bearer wrong")
        await main.handle(ws)
        assert ws.close_code == 1008

    run(scenario())
    assert accept == [("cam-01", "wrong")]
    assert encoders == []
    assert main.active == {}


def test_frames_reach_the_encoder(accept, encoders):
    async def scenario():
        ws = FakeSocket(JPEG)
        task = asyncio.create_task(main.handle(ws))
        while not encoders:
            await asyncio.sleep(0)
        assert await encoders[0].frames.get() == JPEG
        assert main.active == {"cam-01": ws}
        ws.disconnect()
        await task

    run(scenario())
    assert encoders[0].command[-1].endswith("/cam-01")
    assert encoders[0].returncode is not None
    assert main.seen == {"cam-01"}
    assert main.active == {}


@pytest.mark.parametrize("message", ["text", b"", b"not a jpeg"])
def test_message_that_is_not_jpeg_closes_the_connection(message, accept, encoders):
    async def scenario():
        ws = FakeSocket(message)
        await main.handle(ws)
        assert ws.close_code == 1003

    run(scenario())
    assert main.seen == set()
    assert encoders[0].returncode is not None


def test_silent_camera_is_disconnected(accept, encoders, monkeypatch):
    monkeypatch.setattr(main, "IDLE_TIMEOUT", 0)

    async def scenario():
        ws = FakeSocket()
        await main.handle(ws)
        assert ws.close_code == 1001

    run(scenario())
    assert main.active == {}
    assert encoders[0].returncode is not None


@pytest.mark.parametrize("error", [BrokenPipeError(), ConnectionResetError()])
def test_encoder_failure_closes_the_connection(error, accept, monkeypatch):
    async def start(*command, stdin):
        return FakeEncoder(error)

    monkeypatch.setattr(main.asyncio, "create_subprocess_exec", start)

    async def scenario():
        ws = FakeSocket(JPEG)
        await main.handle(ws)
        assert ws.close_code == 1011

    run(scenario())
    assert main.active == {}


def test_new_connection_replaces_the_old_one(accept, encoders):
    async def scenario():
        old, new = FakeSocket(), FakeSocket()
        old_task = asyncio.create_task(main.handle(old))
        while len(encoders) < 1:
            await asyncio.sleep(0)
        new_task = asyncio.create_task(main.handle(new))
        await old_task
        while len(encoders) < 2:
            await asyncio.sleep(0)
        assert old.close_code == 1012
        assert new.close_code is None
        # The end of the old connection must not remove the new one.
        assert main.active == {"cam-01": new}
        new.disconnect()
        await new_task

    run(scenario())
    assert main.active == {}


def test_slow_encoder_drops_the_oldest_frames():
    async def scenario():
        frames = [JPEG + bytes([number]) for number in range(4)]
        ws = FakeSocket(*frames, None)
        queue = asyncio.Queue(maxsize=2)
        with pytest.raises(ConnectionClosedError):
            await main.receive(ws, "cam-01", queue)
        assert [queue.get_nowait(), queue.get_nowait()] == frames[2:]

    run(scenario())


class FakeResponse:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


@pytest.fixture
def backend(monkeypatch):
    """Replace the Backend: set `result` to a status or an exception, read `request`."""
    state = SimpleNamespace(result=200, request=None)

    def urlopen(request, timeout):
        state.request = request
        if isinstance(state.result, Exception):
            raise state.result
        return FakeResponse(state.result)

    monkeypatch.setattr(main, "BACKEND_URL", "http://backend:8000")
    monkeypatch.setattr(main, "INTERNAL_TOKEN", "internal")
    monkeypatch.setattr(main.urllib.request, "urlopen", urlopen)
    return state


def http_error(status):
    return urllib.error.HTTPError("http://backend", status, "", {}, io.BytesIO())


def test_valid_token_is_accepted(backend):
    assert main.verify_with_backend("cam-01", "secret") is True
    assert backend.request.full_url == "http://backend:8000/api/v1/internal/device-auth"
    assert backend.request.get_header("Authorization") == "Bearer internal"
    assert json.loads(backend.request.data) == {
        "camera_id": "cam-01",
        "token": "secret",
    }


@pytest.mark.parametrize(
    "result",
    [
        204,
        http_error(401),
        http_error(500),
        urllib.error.URLError("refused"),
        TimeoutError(),
        ConnectionResetError(),
    ],
)
def test_authentication_fails_closed(result, backend):
    backend.result = result
    assert main.verify_with_backend("cam-01", "secret") is False


def test_seen_cameras_are_reported(backend):
    main.report_seen(["cam-01", "cam-02"])
    assert backend.request.full_url.endswith("/api/v1/internal/cameras/seen")
    assert json.loads(backend.request.data) == {"camera_ids": ["cam-01", "cam-02"]}


@pytest.mark.parametrize(
    "error", [http_error(500), TimeoutError(), main.http.client.BadStatusLine("")]
)
def test_failed_report_is_ignored(error, backend):
    backend.result = error
    main.report_seen(["cam-01"])


def test_report_loop_sends_each_camera_once(monkeypatch):
    reports = []
    monkeypatch.setattr(main, "REPORT_INTERVAL", 0)
    monkeypatch.setattr(main, "report_seen", reports.append)
    main.seen.update({"cam-02", "cam-01"})

    async def scenario():
        task = asyncio.create_task(main.report_loop())
        while not reports:
            await asyncio.sleep(0)
        for _ in range(10):
            await asyncio.sleep(0)
        task.cancel()

    run(scenario())
    assert reports == [["cam-01", "cam-02"]]
    assert main.seen == set()


@pytest.mark.parametrize(
    ("header", "token"),
    [("Bearer abc", "abc"), ("bearer abc", "abc"), ("Basic abc", ""), ("", "")],
)
def test_bearer_token(header, token):
    assert main.bearer_token(header) == token
