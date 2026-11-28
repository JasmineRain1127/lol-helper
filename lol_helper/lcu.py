from __future__ import annotations

import base64
import ctypes
import http.client
import json
import os
import re
import ssl
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .autostart import find_lol_pids


class LCUError(RuntimeError):
    pass


class LCUNotRunning(LCUError):
    pass


class LCUPermissionDenied(LCUNotRunning):
    pass


class LCUResponseError(LCUError):
    def __init__(self, status: int, body: Any):
        super().__init__(f"LCU 返回 HTTP {status}: {body}")
        self.status = status
        self.body = body


@dataclass(frozen=True, slots=True)
class Credentials:
    port: int
    token: str


def _extract_credentials(command_line: str) -> Credentials | None:
    port = re.search(r"--app-port(?:=|\s+)(\d+)", command_line)
    token = re.search(r'--remoting-auth-token(?:=|\s+)"?([^\s"]+)"?', command_line)
    if not port or not token:
        return None
    return Credentials(int(port.group(1)), token.group(1))


def _credentials_from_lockfile(path: Path) -> Credentials | None:
    try:
        parts = path.read_text(encoding="utf-8").strip().split(":")
        if len(parts) >= 5 and parts[2].isdigit() and parts[3]:
            return Credentials(int(parts[2]), parts[3])
    except (OSError, UnicodeError):
        pass
    return None


def _lockfile_candidates() -> list[Path]:
    candidates: list[Path] = []
    for drive in "CDEFG":
        for relative in (
            "Riot Games/League of Legends/lockfile",
            "WeGameApps/英雄联盟/LeagueClient/lockfile",
            "Program Files/Riot Games/League of Legends/lockfile",
        ):
            candidates.append(Path(f"{drive}:/{relative}"))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Riot Games" / "League of Legends" / "lockfile")
    return candidates


def is_elevated() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def restart_as_admin() -> bool:
    if is_elevated():
        return False
    if getattr(sys, "frozen", False):
        executable = sys.executable
        parameters = subprocess.list2cmdline(sys.argv[1:])
        working_directory = str(Path(sys.executable).resolve().parent)
    else:
        executable = sys.executable
        script = str(Path(sys.argv[0]).resolve())
        parameters = subprocess.list2cmdline([script, *sys.argv[1:]])
        working_directory = str(Path.cwd())
    result = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", executable, parameters, working_directory, 1
    )
    return result > 32


def discover_credentials() -> Credentials:
    # Fast zero-subprocess check: avoid spawning PowerShell while LOL is not running.
    pids = find_lol_pids()
    if pids is not None and not pids:
        raise LCUNotRunning("未发现已启动的 LeagueClientUx.exe")

    # Prefer reading lockfile directly before spawning PowerShell.
    for path in _lockfile_candidates():
        credentials = _credentials_from_lockfile(path)
        if credentials:
            return credentials

    script = (
        "$p=Get-CimInstance Win32_Process -Filter \"Name='LeagueClientUx.exe'\" | "
        "Select-Object -First 1 -ExpandProperty CommandLine; if($p){$p}"
    )
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            creationflags=flags,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LCUNotRunning("无法查询英雄联盟客户端进程") from exc
    credentials = _extract_credentials(result.stdout)
    if credentials:
        return credentials

    if pids:
        raise LCUPermissionDenied("检测到客户端，但无权读取 LCU 凭据；请以管理员身份重启助手")
    try:
        probe = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "if(Get-Process LeagueClientUx -ErrorAction SilentlyContinue){'running'}",
            ],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=flags,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        probe = None
    if probe and "running" in probe.stdout:
        raise LCUPermissionDenied("检测到客户端，但无权读取 LCU 凭据；请以管理员身份重启助手")
    raise LCUNotRunning("未发现已启动的 LeagueClientUx.exe")


class LCUClient:
    """Thread-safe local LCU HTTPS client using persistent keep-alive connections."""

    def __init__(self, credentials: Credentials | None = None, timeout: float = 2.0):
        self.credentials = credentials or discover_credentials()
        self.timeout = timeout
        self._ssl_context = ssl._create_unverified_context()
        self._auth_header = "Basic " + base64.b64encode(
            f"riot:{self.credentials.token}".encode()
        ).decode()
        self._lock = threading.Lock()
        self._conn: http.client.HTTPSConnection | None = None

    def _reset_connection(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None

    def close(self) -> None:
        with self._lock:
            self._reset_connection()

    def _raw_request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        content_type: str | None = "application/json",
    ) -> tuple[int, bytes]:
        if not path.startswith("/"):
            path = "/" + path
        headers = {
            "Authorization": self._auth_header,
            "Connection": "keep-alive",
        }
        if content_type:
            headers["Content-Type"] = content_type

        with self._lock:
            last_error: Exception | None = None
            for attempt in range(2):
                reused = self._conn is not None
                if self._conn is None:
                    self._conn = http.client.HTTPSConnection(
                        "127.0.0.1",
                        self.credentials.port,
                        timeout=self.timeout,
                        context=self._ssl_context,
                    )
                try:
                    self._conn.request(method.upper(), path, body=body, headers=headers)
                    response = self._conn.getresponse()
                    payload = response.read()
                    status = response.status
                    if response.will_close:
                        self._reset_connection()
                    return status, payload
                except (http.client.HTTPException, TimeoutError, OSError) as exc:
                    last_error = exc
                    self._reset_connection()
                    if reused and attempt == 0:
                        continue
                    break
            raise LCUNotRunning("LCU 连接已断开") from last_error

    def request(self, method: str, path: str, data: Any = None) -> Any:
        raw = None if data is None else json.dumps(data).encode("utf-8")
        status, payload = self._raw_request(method, path, body=raw, content_type="application/json")
        if status >= 400:
            text = payload.decode("utf-8", errors="replace")
            try:
                parsed: Any = json.loads(text)
            except ValueError:
                parsed = text
            raise LCUResponseError(status, parsed)
        return json.loads(payload) if payload else None

    def get_bytes(self, path: str) -> bytes:
        status, payload = self._raw_request("GET", path, body=None, content_type=None)
        if status >= 400:
            raise LCUResponseError(status, payload.decode("utf-8", errors="replace"))
        return payload

    def get(self, path: str) -> Any:
        return self.request("GET", path)

    def post(self, path: str, data: Any = None) -> Any:
        return self.request("POST", path, data)

    def patch(self, path: str, data: Any) -> Any:
        return self.request("PATCH", path, data)
