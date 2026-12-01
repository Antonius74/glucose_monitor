"""Shared E2E fixtures: DB isolation, TestClient, live uvicorn, mock/offline Ollama, and CDP browser."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator

import httpx
import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
VENV_PYTHON = REPO_ROOT / ".venv" / "bin" / "python"
SHOWCASE_DB_PATH = REPO_ROOT / "glucose_monitor.db"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app.analytics  # noqa: E402
import app.database  # noqa: E402
import app.main  # noqa: E402
import app.ollama_client  # noqa: E402
from tests.e2e.cdp_browser import CDPBrowser  # noqa: E402


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "browser: Headless Chrome CDP E2E tests (requires BypassSandbox: true)",
    )
    config.addinivalue_line(
        "markers",
        "ios: Native iOS Xcode build/XCTest & contract alignment tests (requires BypassSandbox: true)",
    )


def _file_sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def clear_app_caches() -> None:
    """Reset module-level app globals and any ML prediction caches across isolated tests."""
    app.main._last_tick_at = datetime.now(timezone.utc)

    for name, val in list(vars(app.analytics).items()):
        if "cache" in name.lower():
            if isinstance(val, (dict, list, set)):
                val.clear()
            elif callable(val) and hasattr(val, "cache_clear"):
                val.cache_clear()
        elif callable(val) and hasattr(val, "cache_clear"):
            val.cache_clear()

    for attr in (
        "_predict_cache_entry",
        "_ml_cache",
        "_prediction_cache",
        "_model_cache",
        "_cache_ts",
    ):
        if hasattr(app.analytics, attr):
            cur = getattr(app.analytics, attr)
            if isinstance(cur, dict):
                cur.clear()
            elif isinstance(cur, (int, float)):
                setattr(app.analytics, attr, 0.0)
            else:
                setattr(app.analytics, attr, None)


def get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(autouse=True, scope="function")
def isolated_db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Isolate every E2E test to a fresh SQLite DB and verify app.database.DB_PATH never points to showcase DB."""
    db_path = tmp_path / "e2e_glucose.db"
    monkeypatch.setattr(app.database, "DB_PATH", db_path)
    monkeypatch.setenv("GLUCOSE_DB_PATH", str(db_path))
    clear_app_caches()
    try:
        yield db_path
    finally:
        clear_app_caches()
        assert app.database.DB_PATH == db_path
        assert app.database.DB_PATH.resolve() != SHOWCASE_DB_PATH.resolve()


@pytest.fixture(scope="function")
def client_factory(isolated_db_path: Path) -> Callable[[], TestClient]:
    """Factory creating TestClient(app) instances without importing app.main in test modules."""
    def _make_client() -> TestClient:
        return TestClient(app.main.app)

    return _make_client


@pytest.fixture(scope="function")
def client(isolated_db_path: Path) -> Iterator[TestClient]:
    """Yield an in-process FastAPI TestClient running full lifespan against isolated_db_path."""
    with TestClient(app.main.app) as tc:
        yield tc


# --- In-Process Sandbox-Safe Mock Ollama (httpx.MockTransport) ---


class _SplitChunkAsyncStream(httpx.AsyncByteStream):
    """AsyncByteStream splitting NDJSON lines across multiple byte chunks to test SSE buffering."""

    def __init__(self, lines: list[str], split_lines: bool = True) -> None:
        self._chunks: list[bytes] = []
        for line in lines:
            raw = line.encode("utf-8")
            if split_lines and len(raw) > 8:
                mid = len(raw) // 2
                self._chunks.append(raw[:mid])
                self._chunks.append(raw[mid:])
            else:
                self._chunks.append(raw)

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk


class MockOllamaController:
    """In-process httpx.MockTransport Ollama double for sandbox-safe TestClient tests."""

    def __init__(self) -> None:
        self.base_url = "http://mock-ollama.local"
        self.models: list[dict[str, Any]] = [
            {
                "name": "mock-gluco:latest",
                "size": 4_200_000_000,
                "modified_at": "2026-11-20T10:00:00Z",
                "details": {"family": "gemma4"},
            },
            {
                "name": "gemma4:31b-cloud",
                "size": 18_000_000_000,
                "modified_at": "2026-11-20T10:00:00Z",
                "details": {"family": "gemma4"},
            },
        ]
        self.stream_tokens: list[str] = ["Analisi ", "CGM ", "completata."]
        self.reply_text: str | None = None
        self.fail_status: int | None = None
        self.split_json_lines: bool = False
        self.requests: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        raw_body = request.content.decode("utf-8", errors="replace") if request.content else ""
        try:
            body = json.loads(raw_body) if raw_body else {}
        except json.JSONDecodeError:
            body = {"_raw": raw_body}

        path = request.url.path
        self.requests.append(
            {
                "method": request.method,
                "url": str(request.url),
                "path": path,
                "body": body,
            }
        )

        if self.fail_status is not None:
            return httpx.Response(
                status_code=self.fail_status,
                json={"error": f"Simulated Ollama HTTP {self.fail_status}"},
            )

        if request.method == "GET" and path == "/api/tags":
            return httpx.Response(status_code=200, json={"models": self.models})

        if request.method == "POST" and path in ("/api/chat", "/api/generate"):
            model = body.get("model", "mock-gluco:latest") if isinstance(body, dict) else "mock-gluco:latest"
            stream = bool(body.get("stream", True)) if isinstance(body, dict) else True
            tokens = [self.reply_text] if self.reply_text is not None else list(self.stream_tokens)
            full_text = "".join(tokens)

            if not stream:
                if path == "/api/chat":
                    return httpx.Response(
                        status_code=200,
                        json={
                            "model": model,
                            "message": {"role": "assistant", "content": full_text},
                            "done": True,
                        },
                    )
                return httpx.Response(
                    status_code=200,
                    json={"model": model, "response": full_text, "done": True},
                )

            ndjson_lines: list[str] = []
            for tok in tokens:
                if path == "/api/chat":
                    obj = {"model": model, "message": {"role": "assistant", "content": tok}, "done": False}
                else:
                    obj = {"model": model, "response": tok, "done": False}
                ndjson_lines.append(json.dumps(obj) + "\n")
            if path == "/api/chat":
                ndjson_lines.append(
                    json.dumps({"model": model, "message": {"role": "assistant", "content": ""}, "done": True}) + "\n"
                )
            else:
                ndjson_lines.append(json.dumps({"model": model, "response": "", "done": True}) + "\n")

            return httpx.Response(
                status_code=200,
                headers={"Content-Type": "application/x-ndjson"},
                stream=_SplitChunkAsyncStream(ndjson_lines, split_lines=self.split_json_lines),
            )

        return httpx.Response(status_code=404, json={"error": f"Not found: {path}"})


@pytest.fixture(scope="function")
def mock_ollama(monkeypatch: pytest.MonkeyPatch) -> MockOllamaController:
    """Patch app.ollama_client to use an in-process httpx.MockTransport (sandbox-safe)."""
    controller = MockOllamaController()
    real_async_client = httpx.AsyncClient

    def _mock_async_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs.setdefault("transport", httpx.MockTransport(controller.handler))
        return real_async_client(*args, **kwargs)

    monkeypatch.setenv("OLLAMA_BASE_URL", controller.base_url)
    monkeypatch.setattr(app.ollama_client, "OLLAMA_BASE_URL", controller.base_url)
    monkeypatch.setattr(app.ollama_client.httpx, "AsyncClient", _mock_async_client)
    return controller


# --- Loopback Mock Ollama HTTP/SSE Server (for live_server / browser tests) ---


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class MockOllamaServer:
    """Ephemeral ThreadingHTTPServer simulating Ollama /api/tags, /api/chat, /api/generate."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.host = "127.0.0.1"
        self.port = 0
        self.url = ""
        self._server: _ReusableThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

        self.models: list[dict[str, Any]] = [
            {
                "name": "gemma4:31b-cloud",
                "size": 18_000_000_000,
                "modified_at": "2026-11-20T10:00:00Z",
                "details": {"family": "gemma4"},
            },
            {
                "name": "minimax-m3:cloud",
                "size": 12_000_000_000,
                "modified_at": "2026-11-20T10:00:00Z",
                "details": {"family": "minimax"},
            },
        ]
        self.chat_chunks: list[str] = ["Analisi ", "CGM ", "completata."]
        self.generate_chunks: list[str] = ["Risposta ", "generata."]
        self.split_json_lines: bool = False
        self.mid_stream_error: bool = False
        self.delay_seconds: float = 0.0
        self.error_rules: dict[str, dict[str, Any]] = {}
        self.reply_fn: Callable[[str, dict[str, Any]], str | list[str]] | None = None
        self.requests: list[dict[str, Any]] = []

    def set_chunks(self, chunks: list[str]) -> None:
        with self._lock:
            self.chat_chunks = list(chunks)

    def set_reply(self, text: str) -> None:
        with self._lock:
            self.chat_chunks = [text]
            self.generate_chunks = [text]

    def set_models(self, models: list[dict[str, Any]]) -> None:
        with self._lock:
            self.models = list(models)

    def set_error(
        self,
        path: str,
        status: int = 500,
        body: Any = None,
        count: int | None = None,
    ) -> None:
        with self._lock:
            if count is not None and count <= 0:
                self.error_rules.pop(path, None)
                return
            self.error_rules[path] = {
                "status": int(status),
                "body": body if body is not None else {"error": f"Mock error {status}"},
                "remaining": count,
            }

    def clear_errors(self) -> None:
        with self._lock:
            self.error_rules.clear()
            self.mid_stream_error = False

    def reset(self) -> None:
        with self._lock:
            self.chat_chunks = ["Analisi ", "CGM ", "completata."]
            self.generate_chunks = ["Risposta ", "generata."]
            self.split_json_lines = False
            self.mid_stream_error = False
            self.delay_seconds = 0.0
            self.error_rules.clear()
            self.reply_fn = None
            self.requests.clear()

    def _consume_error_rule(self, path: str) -> dict[str, Any] | None:
        with self._lock:
            rule = self.error_rules.get(path)
            if not rule:
                return None
            rem = rule.get("remaining")
            if rem is not None:
                if rem <= 0:
                    self.error_rules.pop(path, None)
                    return None
                if rem == 1:
                    self.error_rules.pop(path, None)
                else:
                    rule["remaining"] = rem - 1
            return dict(rule)

    def start(self) -> MockOllamaServer:
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, status: int, data: Any) -> None:
                payload = json.dumps(data).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)

            def _write_chunk(self, data: bytes) -> None:
                self.wfile.write(f"{len(data):x}\r\n".encode("ascii"))
                self.wfile.write(data)
                self.wfile.write(b"\r\n")
                self.wfile.flush()

            def _record_request(self, method: str, path: str) -> Any:
                raw_len = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(raw_len) if raw_len > 0 else b""
                text = raw.decode("utf-8", errors="replace") if raw else ""
                try:
                    body: Any = json.loads(text) if text else {}
                except json.JSONDecodeError:
                    body = text
                with parent._lock:
                    parent.requests.append(
                        {
                            "method": method,
                            "path": path,
                            "headers": dict(self.headers),
                            "body": body,
                        }
                    )
                return body

            def do_GET(self) -> None:  # noqa: N802
                path = urllib.parse.urlsplit(self.path).path
                self._record_request("GET", path)
                err = parent._consume_error_rule(path)
                if err:
                    self._send_json(err["status"], err["body"])
                    return
                if path == "/api/tags":
                    with parent._lock:
                        models = list(parent.models)
                    self._send_json(200, {"models": models})
                    return
                self._send_json(404, {"error": f"Unknown path: {path}"})

            def do_POST(self) -> None:  # noqa: N802
                path = urllib.parse.urlsplit(self.path).path
                body = self._record_request("POST", path)
                err = parent._consume_error_rule(path)
                if err:
                    self._send_json(err["status"], err["body"])
                    return

                if path not in ("/api/chat", "/api/generate"):
                    self._send_json(404, {"error": f"Unknown path: {path}"})
                    return

                with parent._lock:
                    delay = parent.delay_seconds
                    split = parent.split_json_lines
                    mid_err = parent.mid_stream_error
                    reply_fn = parent.reply_fn
                    default_chunks = (
                        list(parent.chat_chunks) if path == "/api/chat" else list(parent.generate_chunks)
                    )

                if delay > 0:
                    time.sleep(delay)

                payload_dict = body if isinstance(body, dict) else {}
                model = str(payload_dict.get("model", "gemma4:31b-cloud"))
                stream = bool(payload_dict.get("stream", True))

                if reply_fn is not None:
                    custom = reply_fn(path, payload_dict)
                    chunks = [custom] if isinstance(custom, str) else list(custom)
                else:
                    chunks = default_chunks

                if not stream:
                    full_text = "".join(chunks)
                    if path == "/api/chat":
                        self._send_json(
                            200,
                            {
                                "model": model,
                                "message": {"role": "assistant", "content": full_text},
                                "done": True,
                            },
                        )
                    else:
                        self._send_json(
                            200,
                            {"model": model, "response": full_text, "done": True},
                        )
                    return

                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()

                try:
                    for idx, tok in enumerate(chunks):
                        if path == "/api/chat":
                            line = json.dumps(
                                {"model": model, "message": {"role": "assistant", "content": tok}, "done": False}
                            ) + "\n"
                        else:
                            line = json.dumps({"model": model, "response": tok, "done": False}) + "\n"
                        raw_line = line.encode("utf-8")
                        if split and len(raw_line) > 8:
                            mid = len(raw_line) // 2
                            self._write_chunk(raw_line[:mid])
                            time.sleep(0.005)
                            self._write_chunk(raw_line[mid:])
                        else:
                            self._write_chunk(raw_line)

                        if mid_err and idx == 0:
                            err_line = (
                                json.dumps({"error": "simulated mid-stream failure", "done": True}) + "\n"
                            ).encode("utf-8")
                            self._write_chunk(err_line)
                            self.wfile.write(b"0\r\n\r\n")
                            self.wfile.flush()
                            return

                    if path == "/api/chat":
                        done_line = (
                            json.dumps(
                                {"model": model, "message": {"role": "assistant", "content": ""}, "done": True}
                            )
                            + "\n"
                        ).encode("utf-8")
                    else:
                        done_line = (json.dumps({"model": model, "response": "", "done": True}) + "\n").encode(
                            "utf-8"
                        )
                    self._write_chunk(done_line)
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return

        self._server = _ReusableThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self.url = f"http://{self.host}:{self.port}"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="mock-ollama-server",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
            except Exception:
                pass
            try:
                self._server.server_close()
            except Exception:
                pass
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None


@pytest.fixture(scope="function")
def mock_ollama_server() -> Iterator[MockOllamaServer]:
    srv = MockOllamaServer().start()
    try:
        yield srv
    finally:
        srv.stop()


@pytest.fixture(scope="function")
def offline_ollama_url() -> str:
    return "http://127.0.0.1:9"


@pytest.fixture(scope="function")
def offline_ollama(offline_ollama_url: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """Redirect app.ollama_client to unreachable loopback port 9."""
    monkeypatch.setenv("OLLAMA_BASE_URL", offline_ollama_url)
    monkeypatch.setattr(app.ollama_client, "OLLAMA_BASE_URL", offline_ollama_url)
    return offline_ollama_url


@pytest.fixture(scope="function")
def use_mock_ollama(
    mock_ollama_server: MockOllamaServer, monkeypatch: pytest.MonkeyPatch
) -> MockOllamaServer:
    monkeypatch.setenv("OLLAMA_BASE_URL", mock_ollama_server.url)
    monkeypatch.setattr(app.ollama_client, "OLLAMA_BASE_URL", mock_ollama_server.url)
    return mock_ollama_server


@pytest.fixture(scope="function")
def use_offline_ollama(offline_ollama: str) -> str:
    return offline_ollama


# --- Live Uvicorn Subprocess & CDP Browser Fixtures ---


@dataclass
class LiveServer:
    base_url: str
    port: int
    db_path: Path
    ollama_url: str
    log_path: Path
    proc: subprocess.Popen[str]

    def __str__(self) -> str:
        return self.base_url

    def url(self, path: str) -> str:
        return f"{self.base_url}{path if path.startswith('/') else '/' + path}"

    def read_logs(self) -> str:
        return self.log_path.read_text(errors="replace") if self.log_path.exists() else ""

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5.0)


@pytest.fixture(scope="function")
def live_server_factory(tmp_path: Path) -> Iterator[Callable[..., LiveServer]]:
    servers: list[LiveServer] = []
    idx = 0
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _start_server(
        ollama_url: str = "http://127.0.0.1:9",
        db_path: Path | None = None,
        extra_env: dict[str, str] | None = None,
        timeout: float = 20.0,
    ) -> LiveServer:
        nonlocal idx
        idx += 1
        port = get_free_port()
        server_db = db_path or (tmp_path / f"live_server_{idx}.db")
        log_path = tmp_path / f"uvicorn_{port}.log"

        env = os.environ.copy()
        env["PYTHONPATH"] = str(REPO_ROOT)
        env["GLUCOSE_DB_PATH"] = str(server_db)
        env["GLUCOSE_TEST_PORT"] = str(port)
        env["OLLAMA_BASE_URL"] = ollama_url
        if extra_env:
            env.update(extra_env)

        bootstrap = (
            "import os; from pathlib import Path; "
            "import app.database as db; db.DB_PATH = Path(os.environ['GLUCOSE_DB_PATH']); "
            "import app.main, uvicorn; "
            "uvicorn.run(app.main.app, host='127.0.0.1', port=int(os.environ['GLUCOSE_TEST_PORT']), log_level='warning')"
        )

        py_exe = str(VENV_PYTHON if VENV_PYTHON.exists() else sys.executable)
        log_fh = open(log_path, "w+", encoding="utf-8")
        try:
            proc = subprocess.Popen(
                [py_exe, "-c", bootstrap],
                cwd=str(REPO_ROOT),
                env=env,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                text=True,
            )
        finally:
            log_fh.close()

        server = LiveServer(
            base_url=f"http://127.0.0.1:{port}",
            port=port,
            db_path=server_db,
            ollama_url=ollama_url,
            log_path=log_path,
            proc=proc,
        )
        servers.append(server)

        health_url = server.url("/api/health")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                logs = server.read_logs()
                raise RuntimeError(
                    f"uvicorn exited early (code={proc.returncode}).\nLogs:\n{logs[-3000:]}"
                )
            try:
                with opener.open(health_url, timeout=1.0) as resp:
                    if resp.status == 200:
                        data = json.loads(resp.read().decode("utf-8"))
                        if data.get("status") == "ok":
                            return server
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
                pass
            time.sleep(0.1)

        logs = server.read_logs()
        server.stop()
        raise TimeoutError(f"uvicorn did not become healthy within {timeout}s.\nLogs:\n{logs[-3000:]}")

    try:
        yield _start_server
    finally:
        for srv in reversed(servers):
            srv.stop()


@pytest.fixture(scope="function")
def live_server(
    mock_ollama_server: MockOllamaServer,
    live_server_factory: Callable[..., LiveServer],
) -> LiveServer:
    """Start an isolated live uvicorn server connected to mock_ollama_server."""
    return live_server_factory(ollama_url=mock_ollama_server.url)


@pytest.fixture(scope="function")
def cdp_browser(tmp_path: Path) -> Iterator[CDPBrowser]:
    """Launch headless Chrome via pure-stdlib CDPBrowser and guarantee clean teardown."""
    browser = CDPBrowser(user_data_dir=tmp_path / "chrome_profile", viewport=(1440, 900))
    try:
        browser.start()
        yield browser
    finally:
        browser.close()
