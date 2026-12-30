"""Board-side UI regression helpers.

Only the Python standard library is used.  MAGICBOX_TEST_ARTIFACTS is the
artifact directory for this suite; all temporary files (Firefox profiles and
logs, screenshots and JSON results) live there and never inside the repository.
"""

from __future__ import annotations

import base64
import itertools
import json
import os
import signal
import socket
import subprocess as sp
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARTIFACTS = "/userdata/magicbox-tests/ui"
MARIONETTE_PORT = 28951

FIREFOX_PREFS = (
    'user_pref("marionette.port", 28951);\n'
    'user_pref("browser.shell.checkDefaultBrowser", false);\n'
    'user_pref("browser.startup.homepage_override.mstone", "ignore");\n'
    'user_pref("datareporting.policy.dataSubmissionEnabled", false);\n'
)


def artifact_dir() -> Path:
    """Return this suite's artifact directory (default /userdata/magicbox-tests/ui)."""
    configured = os.environ.get("MAGICBOX_TEST_ARTIFACTS") or DEFAULT_ARTIFACTS
    root = Path(configured).expanduser().resolve()
    if root == REPO_ROOT or REPO_ROOT in root.parents:
        raise RuntimeError(
            f"MAGICBOX_TEST_ARTIFACTS must be outside the repository: {root}"
        )
    path = root
    path.mkdir(parents=True, exist_ok=True)
    return path


def json_get(url: str, timeout: float = 5.0):
    with urlopen(url, timeout=timeout) as response:
        return json.load(response)


def http_post(url: str, body, timeout: float = 5.0, headers=None) -> bytes:
    data = body.encode("utf-8") if isinstance(body, str) else body
    request = Request(url, data=data, headers=headers or {}, method="POST")
    with urlopen(request, timeout=timeout) as response:
        return response.read()


def until(test: Callable[[], object], timeout: float, interval: float = 0.2):
    """Poll until test() is truthy, preserving the last error for diagnosis."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = test()
            if last:
                return last
        except Exception as exc:  # transient UI/API state while waiting
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(interval)
    raise RuntimeError(f"timeout after {timeout}s: {last!r}")


def _assert_marionette_port_free() -> None:
    try:
        with socket.create_connection(("127.0.0.1", MARIONETTE_PORT), timeout=0.2):
            pass
    except OSError:
        return
    raise RuntimeError(
        f"Marionette port {MARIONETTE_PORT} is already in use; "
        "refusing to attach to another Firefox"
    )


class Marionette:
    """Small Firefox Marionette client using the lengths-prefixed protocol."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.stream = sock.makefile("rb")
        self._ids = itertools.count(1)

    def _recv(self):
        length = b""
        while True:
            byte = self.stream.read(1)
            if byte == b":":
                break
            if not byte:
                raise EOFError("Marionette connection closed")
            length += byte
        return json.loads(self.stream.read(int(length)))

    def command(self, name: str, **params):
        ident = next(self._ids)
        packet = json.dumps([0, ident, "WebDriver:" + name, params]).encode()
        self.sock.sendall(str(len(packet)).encode() + b":" + packet)
        while True:
            reply = self._recv()
            if reply[0] == 1 and reply[1] == ident:
                break
        if reply[2]:
            raise ValueError(name, reply[2].get("message", "")[:200])
        value = reply[3]
        return value.get("value", value) if isinstance(value, dict) else value

    def execute(self, expression: str, *, filename: str = "ui.js", new_sandbox: bool = False):
        return self.command(
            "ExecuteScript",
            script="return " + expression,
            args=[],
            newSandbox=new_sandbox,
            sandbox="default",
            line=1,
            filename=filename,
        )

    def screenshot(self, name: str) -> None:
        (artifact_dir() / name).write_bytes(
            base64.b64decode(self.command("TakeScreenshot"))
        )

    def close(self) -> None:
        try:
            self.stream.close()
        finally:
            self.sock.close()


@contextmanager
def firefox_session(
    log_name: str,
    *,
    width: int,
    height: int,
) -> Iterator[Marionette]:
    """Start a private headless Firefox and guarantee cleanup of only that process."""
    artifacts = artifact_dir()
    _assert_marionette_port_free()
    profile = tempfile.TemporaryDirectory(prefix="firefox-profile-", dir=artifacts)
    log_file = None
    proc = None
    client = None
    session_started = False
    try:
        Path(profile.name, "user.js").write_text(FIREFOX_PREFS, encoding="utf-8")
        log_file = open(artifacts / log_name, "w", encoding="utf-8")
        proc = sp.Popen(
            [
                "firefox",
                "--headless",
                "--no-remote",
                "--profile",
                profile.name,
                "--marionette",
                "about:blank",
            ],
            stdout=log_file,
            stderr=sp.STDOUT,
            start_new_session=True,
        )
        sock = None
        for _ in range(100):
            if proc.poll() is not None:
                raise RuntimeError("firefox exit " + str(proc.returncode))
            try:
                sock = socket.create_connection(
                    ("127.0.0.1", MARIONETTE_PORT), timeout=2
                )
                break
            except OSError:
                time.sleep(0.25)
        if sock is None:
            raise RuntimeError("timeout waiting for Firefox Marionette")
        sock.settimeout(35)
        client = Marionette(sock)
        client._recv()
        client.command(
            "NewSession",
            capabilities={"alwaysMatch": {"pageLoadStrategy": "normal"}},
        )
        session_started = True
        client.command("SetWindowRect", width=width, height=height)
        yield client
    finally:
        if client is not None:
            if session_started:
                try:
                    client.command("DeleteSession")
                except Exception:
                    pass
            try:
                client.close()
            except Exception:
                pass
        if proc is not None:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            try:
                proc.wait(timeout=10)
            except sp.TimeoutExpired:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                proc.wait()
        if log_file is not None:
            log_file.close()
        profile.cleanup()
