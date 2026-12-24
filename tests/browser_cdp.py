"""Tiny stdlib-only Chrome DevTools Protocol driver for real-browser tests.

No third-party packages are used. It launches the locally installed Chrome
(or Edge) headlessly, talks the minimal WebSocket subset of CDP needed to load
the offline review page, interact with DOM controls and capture downloads.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlparse


class BrowserError(RuntimeError):
    """Raised when the local browser or CDP interaction fails."""


def find_browser() -> str | None:
    candidates = [
        os.environ.get("CHROME_PATH", ""),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("google-chrome") or "",
        shutil.which("chromium") or "",
        shutil.which("chromium-browser") or "",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


class _WebSocket:
    def __init__(self, url: str, timeout: float = 30.0) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "ws" or not parsed.hostname or not parsed.port:
            raise BrowserError(f"unsupported websocket URL: {url}")
        self.sock = socket.create_connection((parsed.hostname, parsed.port), timeout=timeout)
        self.sock.settimeout(timeout)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}:{parsed.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode("ascii"))
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise BrowserError("websocket handshake closed")
            response += chunk
        head, rest = response.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise BrowserError(f"websocket handshake rejected: {head[:200]!r}")
        self._buffer = bytearray(rest)

    def _read_exact(self, count: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < count:
            if self._buffer:
                take = min(count - len(chunks), len(self._buffer))
                chunks.extend(self._buffer[:take])
                del self._buffer[:take]
                continue
            chunk = self.sock.recv(count - len(chunks))
            if not chunk:
                raise BrowserError("websocket closed unexpectedly")
            chunks.extend(chunk)
        return bytes(chunks)

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack(">H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack(">Q", length))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self) -> str:
        fragments = bytearray()
        while True:
            first, second = self._read_exact(2)
            fin = bool(first & 0x80)
            opcode = first & 0x0F
            masked = bool(second & 0x80)
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            payload = self._read_exact(length) if length else b""
            if masked:
                payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
            if opcode == 0x8:
                raise BrowserError("websocket closed by browser")
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x0, 0x2):
                fragments.extend(payload)
                if fin:
                    return fragments.decode("utf-8")

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class ChromeBrowser:
    """Minimal headless Chrome controller using the browser-level CDP session."""

    def __init__(self, *, download_dir: str | Path | None = None) -> None:
        self.executable = find_browser()
        if not self.executable:
            raise BrowserError("no local Chrome/Edge executable found")
        self._temp_dir = tempfile.TemporaryDirectory(prefix="clipagent-chrome-")
        self.user_data_dir = Path(self._temp_dir.name) / "profile"
        self.download_dir = Path(download_dir) if download_dir else Path(self._temp_dir.name) / "downloads"
        self.download_dir.mkdir(parents=True, exist_ok=True)
        self.process: subprocess.Popen | None = None
        self.ws: _WebSocket | None = None
        self.session_id = ""
        self.next_id = 1
        self._stderr_lines: list[str] = []
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "ChromeBrowser":
        self.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def start(self) -> None:
        args = [
            self.executable,
            "--headless=new",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--disable-extensions",
            "--mute-audio",
            "--autoplay-policy=no-user-gesture-required",
            "--allow-file-access-from-files",
            "--remote-debugging-port=0",
            f"--user-data-dir={self.user_data_dir}",
            "--window-size=1280,1600",
            "about:blank",
        ]
        self.process = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

        def drain() -> None:
            assert self.process and self.process.stderr
            for line in self.process.stderr:
                self._stderr_lines.append(line.rstrip())

        self._thread = threading.Thread(target=drain, daemon=True)
        self._thread.start()

        port_file = self.user_data_dir / "DevToolsActivePort"
        deadline = time.time() + 20
        while time.time() < deadline:
            if self.process.poll() is not None:
                raise BrowserError("browser exited before CDP was ready: " + " | ".join(self._stderr_lines[-5:]))
            if port_file.is_file():
                lines = port_file.read_text(encoding="utf-8").splitlines()
                if len(lines) >= 2:
                    self.ws = _WebSocket(f"ws://127.0.0.1:{lines[0]}{lines[1]}")
                    break
            time.sleep(0.05)
        if self.ws is None:
            raise BrowserError("timed out waiting for DevToolsActivePort")
        try:
            self._call("Browser.setDownloadBehavior", {
                "behavior": "allow",
                "downloadPath": str(self.download_dir),
                "eventsEnabled": True,
            })
        except BrowserError:
            pass
        target = self._call("Target.createTarget", {"url": "about:blank"})
        attached = self._call("Target.attachToTarget", {"targetId": target["targetId"], "flatten": True})
        self.session_id = attached["sessionId"]
        self.command("Page.enable")
        self.command("Runtime.enable")

    def _call(self, method: str, params: dict | None = None) -> dict:
        assert self.ws is not None
        command_id = self.next_id
        self.next_id += 1
        message: dict = {"id": command_id, "method": method, "params": params or {}}
        if self.session_id and not method.startswith(("Browser.", "Target.")):
            message["sessionId"] = self.session_id
        self.ws.send_text(json.dumps(message))
        while True:
            reply = json.loads(self.ws.recv_text())
            if reply.get("id") != command_id:
                continue
            if "error" in reply:
                raise BrowserError(f"{method} failed: {reply['error']}")
            return reply.get("result") or {}

    def command(self, method: str, params: dict | None = None) -> dict:
        return self._call(method, params)

    def evaluate(self, expression: str, *, await_promise: bool = True):
        result = self.command(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": await_promise,
                "returnByValue": True,
                "userGesture": True,
            },
        )
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            description = (details.get("exception") or {}).get("description") or details.get("text")
            raise BrowserError(f"JavaScript error: {description}")
        return (result.get("result") or {}).get("value")

    def navigate(self, url: str) -> None:
        self.command("Page.navigate", {"url": url})
        self.wait_until("document.readyState === 'complete'", timeout=30)
        self.wait_until("document.querySelectorAll('video').length > 0 || !document.querySelector('article.clip')", timeout=15)

    def reload(self) -> None:
        self.command("Page.reload", {"ignoreCache": True})
        time.sleep(0.3)
        self.wait_until("document.readyState === 'complete'", timeout=30)
        self.wait_until("document.querySelectorAll('video').length > 0 || !document.querySelector('article.clip')", timeout=15)

    def wait_until(self, expression: str, *, timeout: float = 20.0, interval: float = 0.1):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self.evaluate(expression)
            if last:
                return last
            time.sleep(interval)
        raise BrowserError(f"timed out waiting for: {expression} (last={last!r})")

    def click_element(self, selector: str) -> None:
        """Scroll the element into view and send real mouse input at its center."""
        rect = self.evaluate(
            "(() => {"
            f"const el = document.querySelector({json.dumps(selector)});"
            "if (!el) return null;"
            "el.scrollIntoView({block: 'center', inline: 'center'});"
            "const r = el.getBoundingClientRect();"
            "return {x: r.left + r.width / 2, y: r.top + r.height / 2};"
            "})()"
        )
        if not isinstance(rect, dict):
            raise BrowserError(f"click target not found: {selector}")
        base = {"x": rect["x"], "y": rect["y"], "button": "left", "clickCount": 1}
        self.command("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": rect["x"], "y": rect["y"]})
        self.command("Input.dispatchMouseEvent", {"type": "mousePressed", **base})
        self.command("Input.dispatchMouseEvent", {"type": "mouseReleased", **base})

    def wait_for_download(self, filename: str, *, timeout: float = 20.0) -> Path:
        target = self.download_dir / filename
        deadline = time.time() + timeout
        while time.time() < deadline:
            if target.is_file() and not (self.download_dir / (filename + ".crdownload")).exists():
                return target
            time.sleep(0.1)
        raise BrowserError(f"download did not complete: {filename}")

    def close(self) -> None:
        if self.ws is not None:
            try:
                self._call("Browser.close")
            except Exception:
                pass
            self.ws.close()
            self.ws = None
        if self.process is not None:
            try:
                self.process.wait(timeout=5)
            except Exception:
                self.process.kill()
                try:
                    self.process.wait(timeout=5)
                except Exception:
                    pass
            self.process = None
        self._temp_dir.cleanup()
