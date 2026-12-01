"""Pure Python stdlib Chrome DevTools Protocol (CDP) headless browser driver."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

DEFAULT_CHROME_PATH = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class CdpError(RuntimeError):
    """Raised on CDP protocol errors, JS evaluation exceptions, or Chrome launch failures."""


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_page_ws(
    port: int,
    proc: subprocess.Popen[str],
    stderr_path: Path,
    timeout: float = 15.0,
) -> str:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    list_url = f"http://127.0.0.1:{port}/json/list"
    deadline = time.monotonic() + timeout
    last_err: Exception | None = None

    while time.monotonic() < deadline:
        if proc.poll() is not None:
            stderr_txt = stderr_path.read_text(errors="replace") if stderr_path.exists() else ""
            raise CdpError(
                f"Chrome exited early with code {proc.returncode}.\nstderr:\n{stderr_txt[-2000:]}"
            )
        try:
            with opener.open(list_url, timeout=1.0) as resp:
                if resp.status == 200:
                    targets = json.loads(resp.read().decode("utf-8"))
                    for entry in targets:
                        if entry.get("type") == "page" and entry.get("webSocketDebuggerUrl"):
                            return str(entry["webSocketDebuggerUrl"])
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            last_err = exc
        time.sleep(0.05)

    stderr_txt = stderr_path.read_text(errors="replace") if stderr_path.exists() else ""
    raise CdpError(
        f"Timed out waiting for Chrome CDP page target on port {port} ({last_err}).\n"
        f"stderr:\n{stderr_txt[-2000:]}"
    )


class _CdpWebSocket:
    """Minimal pure-stdlib RFC 6455 WebSocket client for CDP JSON-RPC."""

    def __init__(
        self,
        ws_url: str,
        timeout: float = 10.0,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        parsed = urllib.parse.urlparse(ws_url)
        if parsed.scheme != "ws":
            raise CdpError(f"Unsupported WebSocket URL scheme: {ws_url}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._rx_buf = bytearray()
        self._fragments: list[bytes] = []
        self._assembling = False
        self._next_id = 0
        self._pending_responses: dict[int, dict[str, Any]] = {}
        self._event_queue: list[tuple[str, dict[str, Any]]] = []
        self._on_event = on_event
        self._closed = False

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        self._sock.sendall(req.encode("ascii"))

        while b"\r\n\r\n" not in self._rx_buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise CdpError("WebSocket handshake closed before response headers")
            self._rx_buf.extend(chunk)

        sep_idx = self._rx_buf.index(b"\r\n\r\n")
        header_bytes = bytes(self._rx_buf[:sep_idx])
        del self._rx_buf[: sep_idx + 4]

        header_lines = header_bytes.decode("latin1").split("\r\n")
        status_line = header_lines[0] if header_lines else ""
        if "101" not in status_line:
            raise CdpError(f"WebSocket handshake failed: {status_line}")

        headers: dict[str, str] = {}
        for line in header_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        expected_accept = base64.b64encode(
            hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        if headers.get("sec-websocket-accept") != expected_accept:
            raise CdpError("WebSocket handshake Sec-WebSocket-Accept mismatch")

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self._closed:
            raise CdpError("WebSocket is closed")
        n = len(payload)
        b0 = 0x80 | (opcode & 0x0F)
        if n < 126:
            header = struct.pack("!BB", b0, 0x80 | n)
        elif n <= 65535:
            header = struct.pack("!BBH", b0, 0x80 | 126, n)
        else:
            header = struct.pack("!BBQ", b0, 0x80 | 127, n)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(header + mask + masked)

    def _recv_more(self, min_bytes: int = 1) -> None:
        while len(self._rx_buf) < min_bytes:
            chunk = self._sock.recv(max(4096, min_bytes - len(self._rx_buf)))
            if not chunk:
                self._closed = True
                raise CdpError("WebSocket closed by peer")
            self._rx_buf.extend(chunk)

    def _recv_message(self, timeout: float) -> str:
        self._sock.settimeout(timeout)

        while True:
            self._recv_more(2)
            b0 = self._rx_buf[0]
            b1 = self._rx_buf[1]
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            offset = 2

            if length == 126:
                self._recv_more(offset + 2)
                (length,) = struct.unpack_from("!H", self._rx_buf, offset)
                offset += 2
            elif length == 127:
                self._recv_more(offset + 8)
                (length,) = struct.unpack_from("!Q", self._rx_buf, offset)
                offset += 8

            mask_offset = offset
            if masked:
                offset += 4

            frame_end = offset + length
            self._recv_more(frame_end)

            mask_key = bytes(self._rx_buf[mask_offset : mask_offset + 4]) if masked else b""
            payload = bytes(self._rx_buf[offset:frame_end])
            del self._rx_buf[:frame_end]

            if masked and payload:
                payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

            if opcode == 0x8:  # Close
                try:
                    self._send_frame(0x8, b"")
                except OSError:
                    pass
                self._closed = True
                self._fragments.clear()
                self._assembling = False
                raise CdpError("WebSocket closed by target")
            if opcode == 0x9:  # Ping -> Pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # Pong
                continue

            if opcode in (0x1, 0x2):
                if fin and not self._assembling:
                    return payload.decode("utf-8", errors="replace")
                self._fragments = [payload]
                self._assembling = True
                if fin:
                    out = b"".join(self._fragments).decode("utf-8", errors="replace")
                    self._fragments.clear()
                    self._assembling = False
                    return out
            elif opcode == 0x0:
                if not self._assembling:
                    raise CdpError("Unexpected WebSocket continuation frame")
                self._fragments.append(payload)
                if fin:
                    out = b"".join(self._fragments).decode("utf-8", errors="replace")
                    self._fragments.clear()
                    self._assembling = False
                    return out
            else:
                self._fragments.clear()
                self._assembling = False
                raise CdpError(f"Unsupported WebSocket opcode: {opcode}")

    def _dispatch_raw(self, raw_text: str) -> dict[str, Any]:
        msg = json.loads(raw_text)
        if "method" in msg and "id" not in msg:
            method = str(msg["method"])
            params = msg.get("params") or {}
            if self._on_event is not None:
                self._on_event(method, params)
            self._event_queue.append((method, params))
        return msg

    def send_fire_and_forget(self, method: str, params: dict[str, Any] | None = None) -> int:
        self._next_id += 1
        cmd_id = self._next_id
        payload = json.dumps({"id": cmd_id, "method": method, "params": params or {}}).encode("utf-8")
        self._send_frame(0x1, payload)
        return cmd_id

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        cmd_id = self.send_fire_and_forget(method, params)
        if cmd_id in self._pending_responses:
            msg = self._pending_responses.pop(cmd_id)
            if "error" in msg:
                raise CdpError(f"CDP error for {method}: {msg['error']}")
            return dict(msg.get("result") or {})

        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"CDP call '{method}' timed out after {timeout}s")
            try:
                raw_text = self._recv_message(max(0.01, remaining))
            except (socket.timeout, TimeoutError) as exc:
                raise TimeoutError(f"CDP call '{method}' timed out after {timeout}s") from exc

            msg = self._dispatch_raw(raw_text)
            if "id" in msg:
                msg_id = int(msg["id"])
                if msg_id == cmd_id:
                    if "error" in msg:
                        raise CdpError(f"CDP error for {method}: {msg['error']}")
                    return dict(msg.get("result") or {})
                self._pending_responses[msg_id] = msg

    def pump(self, duration: float = 0.05) -> None:
        if self._closed:
            return
        orig_timeout = self._sock.gettimeout()
        deadline = time.monotonic() + max(0.0, duration)
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    raw_text = self._recv_message(max(0.005, min(0.05, remaining)))
                except (socket.timeout, TimeoutError):
                    break
                msg = self._dispatch_raw(raw_text)
                if "id" in msg:
                    self._pending_responses[int(msg["id"])] = msg
        finally:
            try:
                self._sock.settimeout(orig_timeout)
            except OSError:
                pass

    def close(self) -> None:
        if not self._closed:
            try:
                self._send_frame(0x8, b"")
            except OSError:
                pass
            self._closed = True
        try:
            self._sock.close()
        except OSError:
            pass


class CDPBrowser:
    """Headless Chrome controller using pure stdlib HTTP + RFC 6455 WebSocket CDP."""

    def __init__(
        self,
        user_data_dir: Path | str | None = None,
        chrome_path: str | None = None,
        viewport: tuple[int, int] = (1440, 900),
        launch_timeout: float = 15.0,
        auto_accept_dialogs: bool = True,
        auto_start: bool = True,
    ) -> None:
        self._chrome_path = chrome_path or os.environ.get("CHROME_PATH", DEFAULT_CHROME_PATH)
        self._viewport = viewport
        self._launch_timeout = launch_timeout
        self._auto_accept_dialogs = auto_accept_dialogs

        if user_data_dir is None:
            self._temp_dir: tempfile.TemporaryDirectory[str] | None = tempfile.TemporaryDirectory(
                prefix="glucopulse_cdp_"
            )
            self._user_data_dir = Path(self._temp_dir.name)
        else:
            self._temp_dir = None
            self._user_data_dir = Path(user_data_dir)
            self._user_data_dir.mkdir(parents=True, exist_ok=True)

        self._proc: subprocess.Popen[str] | None = None
        self._stderr_file: Any = None
        self._ws: _CdpWebSocket | None = None
        self._started = False

        self.console_errors: list[dict[str, Any]] = []
        self.page_errors: list[dict[str, Any]] = []
        self.failed_requests: list[dict[str, Any]] = []
        self.external_failed_requests: list[dict[str, Any]] = []
        self.dialogs: list[dict[str, Any]] = []
        self._requests: dict[str, dict[str, Any]] = {}

        if auto_start:
            self.start()

    def start(self) -> CDPBrowser:
        if self._started:
            return self
        if not Path(self._chrome_path).exists():
            raise CdpError(f"Google Chrome binary not found at: {self._chrome_path}")

        port = _find_free_port()
        stderr_path = self._user_data_dir / "chrome_stderr.log"
        self._stderr_file = open(stderr_path, "w+", encoding="utf-8")

        cmd = [
            self._chrome_path,
            "--headless=new",
            "--disable-gpu",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={self._user_data_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            f"--window-size={self._viewport[0]},{self._viewport[1]}",
            "about:blank",
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=self._stderr_file,
            text=True,
        )
        try:
            ws_url = _wait_for_page_ws(
                port=port,
                proc=self._proc,
                stderr_path=stderr_path,
                timeout=self._launch_timeout,
            )
            self._ws = _CdpWebSocket(ws_url, timeout=10.0, on_event=self._handle_event)
            self._ws.call("Page.enable")
            self._ws.call("Runtime.enable")
            self._ws.call("Network.enable")
            self._started = True
            self.set_viewport(self._viewport[0], self._viewport[1])
            return self
        except Exception:
            self.close()
            raise

    def __enter__(self) -> CDPBrowser:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _require_ws(self) -> _CdpWebSocket:
        if not self._started or self._ws is None:
            raise CdpError("CDPBrowser is not started")
        return self._ws

    def _handle_event(self, method: str, params: dict[str, Any]) -> None:
        if method == "Runtime.consoleAPICalled":
            if params.get("type") == "error":
                args_list = params.get("args") or []
                parts = [
                    str(arg.get("value", arg.get("description", "")))
                    for arg in args_list
                ]
                self.console_errors.append(
                    {
                        "text": " ".join(p for p in parts if p).strip(),
                        "args": args_list,
                    }
                )
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails") or {}
            exc_obj = details.get("exception") or {}
            self.page_errors.append(
                {
                    "text": details.get("text", ""),
                    "description": exc_obj.get("description", ""),
                    "url": details.get("url", ""),
                    "line": details.get("lineNumber"),
                }
            )
        elif method == "Network.requestWillBeSent":
            req_id = params.get("requestId")
            req = params.get("request") or {}
            if req_id:
                self._requests[str(req_id)] = {
                    "url": req.get("url", ""),
                    "method": req.get("method", "GET"),
                    "type": params.get("type", ""),
                }
        elif method == "Network.loadingFinished":
            req_id = params.get("requestId")
            if req_id:
                self._requests.pop(str(req_id), None)
        elif method == "Network.responseReceived":
            resp = params.get("response") or {}
            url = str(resp.get("url", ""))
            status = int(resp.get("status", 0) or 0)
            parsed = urllib.parse.urlparse(url)
            path = parsed.path or ""
            is_local = (not parsed.hostname) or (parsed.hostname in _LOCAL_HOSTS)

            if is_local:
                if status >= 500 or (
                    status >= 400 and (path.startswith("/api/") or path.startswith("/static/"))
                ):
                    self.failed_requests.append(
                        {"url": url, "status": status, "type": params.get("type", "")}
                    )
            elif status >= 400:
                self.external_failed_requests.append(
                    {"url": url, "status": status, "type": params.get("type", "")}
                )
        elif method == "Network.loadingFailed":
            req_id = str(params.get("requestId", ""))
            req_meta = self._requests.pop(req_id, {})
            if params.get("canceled"):
                return
            url = str(req_meta.get("url", ""))
            parsed = urllib.parse.urlparse(url)
            entry = {
                "url": url,
                "error_text": params.get("errorText", "loadingFailed"),
                "type": req_meta.get("type", ""),
            }
            if (not parsed.hostname) or (parsed.hostname in _LOCAL_HOSTS):
                self.failed_requests.append(entry)
            else:
                self.external_failed_requests.append(entry)
        elif method == "Page.javascriptDialogOpening":
            self.dialogs.append(
                {
                    "type": params.get("type", ""),
                    "message": params.get("message", ""),
                    "url": params.get("url", ""),
                }
            )
            if self._auto_accept_dialogs and self._ws is not None:
                try:
                    self._ws.send_fire_and_forget(
                        "Page.handleJavaScriptDialog", {"accept": True}
                    )
                except (OSError, CdpError):
                    pass

    def navigate(self, url: str, wait_load: bool = True, timeout: float = 15.0) -> None:
        ws = self._require_ws()
        ws._event_queue.clear()
        ws.call("Page.navigate", {"url": url}, timeout=timeout)
        if wait_load:
            target_parsed = urllib.parse.urlparse(url)
            target_norm = (
                target_parsed.scheme,
                target_parsed.netloc,
                target_parsed.path or "/",
            )
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                ws.pump(0.05)
                if any(m == "Page.loadEventFired" for m, _ in ws._event_queue):
                    break
                try:
                    state = self.eval(
                        "({readyState: document.readyState, href: window.location.href})",
                        timeout=max(0.5, min(2.0, deadline - time.monotonic())),
                    )
                except (CdpError, TimeoutError):
                    state = None
                if any(m == "Page.loadEventFired" for m, _ in ws._event_queue):
                    break
                if isinstance(state, dict) and state.get("readyState") == "complete":
                    cur_parsed = urllib.parse.urlparse(str(state.get("href", "")))
                    cur_norm = (
                        cur_parsed.scheme,
                        cur_parsed.netloc,
                        cur_parsed.path or "/",
                    )
                    if cur_norm == target_norm:
                        break
            ws.pump(0.05)

    def eval(self, js_expr: str, timeout: float = 10.0, await_promise: bool = True) -> Any:
        ws = self._require_ws()
        result = ws.call(
            "Runtime.evaluate",
            {
                "expression": js_expr,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
            timeout=timeout,
        )
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            raise CdpError(f"JS evaluation exception: {details}")
        return (result.get("result") or {}).get("value")

    def wait_for(self, js_expr: str, timeout: float = 10.0, interval: float = 0.1) -> Any:
        ws = self._require_ws()
        deadline = time.monotonic() + timeout
        last_val: Any = None
        while time.monotonic() < deadline:
            try:
                last_val = self.eval(js_expr, timeout=max(1.0, min(5.0, timeout)))
                if last_val:
                    return last_val
            except CdpError:
                pass
            ws.pump(0.02)
            time.sleep(interval)
        raise TimeoutError(f"wait_for timed out after {timeout}s: {js_expr} (last={last_val!r})")

    def click(self, selector: str, timeout: float = 5.0) -> None:
        sel_js = json.dumps(selector)
        self.wait_for(
            f"(() => {{ const el = document.querySelector({sel_js}); return !!el && !el.disabled; }})()",
            timeout=timeout,
        )
        self.eval(
            f"(() => {{ const el = document.querySelector({sel_js}); "
            "el.scrollIntoView({block: 'center', inline: 'center'}); el.click(); return true; })()"
        )
        self._require_ws().pump(0.02)

    def fill(self, selector: str, value: str | int | float, timeout: float = 5.0) -> None:
        sel_js = json.dumps(selector)
        val_js = json.dumps(str(value))
        self.wait_for(f"Boolean(document.querySelector({sel_js}))", timeout=timeout)
        self.eval(
            f"""(() => {{
                const el = document.querySelector({sel_js});
                if (!el) throw new Error('Element not found: ' + {sel_js});
                el.focus();
                const proto = el.tagName === 'TEXTAREA'
                    ? window.HTMLTextAreaElement.prototype
                    : window.HTMLInputElement.prototype;
                const desc = Object.getOwnPropertyDescriptor(proto, 'value');
                if (desc && desc.set) {{
                    desc.set.call(el, {val_js});
                }} else {{
                    el.value = {val_js};
                }}
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                return el.value;
            }})()"""
        )
        self._require_ws().pump(0.02)

    def select(self, selector: str, value: str, timeout: float = 5.0) -> None:
        sel_js = json.dumps(selector)
        val_js = json.dumps(str(value))
        self.wait_for(f"Boolean(document.querySelector({sel_js}))", timeout=timeout)
        ok = self.eval(
            f"""(() => {{
                const el = document.querySelector({sel_js});
                if (!el) return 'missing';
                const opts = Array.from(el.options || []).map(o => o.value);
                if (!opts.includes({val_js})) return 'no_option:' + opts.join(',');
                el.value = {val_js};
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                return 'ok';
            }})()"""
        )
        if ok != "ok":
            raise ValueError(f"Cannot select {value!r} on {selector!r}: {ok}")
        self._require_ws().pump(0.02)

    def set_viewport(
        self,
        width: int,
        height: int,
        device_scale_factor: float = 1.0,
        mobile: bool | None = None,
    ) -> None:
        ws = self._require_ws()
        if mobile is None:
            mobile = width < 768
        ws.call(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": int(width),
                "height": int(height),
                "deviceScaleFactor": float(device_scale_factor),
                "mobile": bool(mobile),
            },
        )

    def clear_events(self) -> None:
        self.console_errors.clear()
        self.page_errors.clear()
        self.failed_requests.clear()
        self.external_failed_requests.clear()
        self.dialogs.clear()

    def assert_clean(
        self,
        allow_console_errors: bool = False,
        allow_page_errors: bool = False,
        allow_failed_requests: bool = False,
    ) -> None:
        if self._started and self._ws is not None:
            self._ws.pump(0.05)

        problems: list[str] = []
        if not allow_console_errors and self.console_errors:
            problems.append(f"console_errors={self.console_errors!r}")
        if not allow_page_errors and self.page_errors:
            problems.append(f"page_errors={self.page_errors!r}")
        if not allow_failed_requests and self.failed_requests:
            problems.append(f"failed_requests={self.failed_requests!r}")
        if problems:
            raise AssertionError("Browser telemetry not clean: " + "; ".join(problems))

    def close(self) -> None:
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._proc is not None:
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=5.0)
            self._proc = None
        if self._stderr_file is not None:
            try:
                self._stderr_file.close()
            except Exception:
                pass
            self._stderr_file = None
        if self._temp_dir is not None:
            try:
                self._temp_dir.cleanup()
            except Exception:
                shutil.rmtree(self._temp_dir.name, ignore_errors=True)
            self._temp_dir = None
        self._started = False
