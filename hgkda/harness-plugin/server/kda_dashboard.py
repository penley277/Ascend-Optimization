"""本地只读 dashboard：展示 kernel 优化流程、轮次与历史。

仅绑定 127.0.0.1；API 需要随机 token。服务运行在 MCP 进程内的守护线程中，
不读取运行目录以外的源码，也不提供任何修改操作。
"""

from __future__ import annotations

import atexit
import html
import json
import os
import secrets
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import kda_core as core

STATE_SCHEMA = "kda.dashboard/v1"
_server: ThreadingHTTPServer | None = None
_server_thread: threading.Thread | None = None
_identity: dict | None = None
_start_lock = threading.Lock()


def state_file() -> Path:
    return core.state_home() / "dashboard.json"


def read_state() -> dict | None:
    value = core.read_json(state_file(), default=None)
    return value if isinstance(value, dict) else None


def _health(port: int, timeout: float = 0.7) -> dict | None:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/healthz", timeout=timeout) as response:
            return json.loads(response.read().decode("utf8"))
    except Exception:
        return None


def dashboard_status() -> dict:
    state = read_state()
    if not state:
        return {"running": False}
    alive = bool(core.pid_alive(int(state.get("pid") or 0)))
    health = _health(int(state.get("port") or 0)) if alive else None
    if not health:
        return {"running": False, "stale": True, "state": state}
    return {
        "running": True,
        "url": state.get("url"),
        "port": state.get("port"),
        "pid": state.get("pid"),
        "started_at": state.get("started_at"),
    }


def _dashboard_dir() -> Path:
    return Path(__file__).resolve().parent / "dashboard"


class Handler(BaseHTTPRequestHandler):
    server_version = "KDA-Dashboard/" + core.PLUGIN_VERSION
    sys_version = ""

    def log_message(self, format, *args):  # noqa: A003
        return

    # ------------------------------------------------------------ 基础

    def _token_ok(self) -> bool:
        token = (self.headers.get("X-KDA-Token") or "").strip()
        query = parse_qs(urlparse(self.path).query)
        supplied = token or (query.get("token") or [""])[0]
        expected = (_identity or {}).get("token") or ""
        return bool(expected) and secrets.compare_digest(str(supplied), str(expected))

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status: int, value):
        body = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, error: Exception):
        if isinstance(error, core.KdaError):
            self._json(400, {"error": "kda_error", "message": str(error)})
            return
        core.log_line("dashboard error: " + traceback.format_exc())
        self._json(500, {"error": type(error).__name__, "message": str(error)})

    def _params(self) -> dict:
        query = parse_qs(urlparse(self.path).query)
        return {key: values[-1] for key, values in query.items() if values}

    # ------------------------------------------------------------ 路由

    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path == "/healthz":
                self._json(200, {"status": "ok", "pid": os.getpid(), "version": core.PLUGIN_VERSION})
                return
            if path in {"/", ""}:
                if not self._token_ok():
                    self._send(403, b"dashboard token required\n", "text/plain; charset=utf-8")
                    return
                page = (_dashboard_dir() / "index.html").read_text(encoding="utf8")
                token = html.escape((_identity or {}).get("token") or "", quote=True)
                base = (self._params().get("base") or "").strip()
                if not base.startswith("/") or base.startswith("//") or ":" in base or "\\" in base:
                    base = ""
                page = page.replace("__KDA_TOKEN__", token)
                page = page.replace("__KDA_BASE__", html.escape(base, quote=True))
                self._send(200, page.encode("utf8"), "text/html; charset=utf-8")
                return
            if path == "/app.js":
                self._send(200, (_dashboard_dir() / "app.js").read_bytes(), "text/javascript; charset=utf-8")
                return
            if path == "/style.css":
                self._send(200, (_dashboard_dir() / "style.css").read_bytes(), "text/css; charset=utf-8")
                return
            if path.startswith("/api/"):
                if not self._token_ok():
                    self._json(403, {"error": "forbidden", "message": "缺少有效 dashboard token"})
                    return
                self._api(path, self._params())
                return
            self._send(404, b"not found\n", "text/plain; charset=utf-8")
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as error:  # noqa: BLE001
            self._error(error)

    def do_POST(self):  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/shutdown":
            if not self._token_ok():
                self._json(403, {"error": "forbidden", "message": "缺少有效 dashboard token"})
                return
            self._json(200, {"status": "stopping", "pid": os.getpid()})
            threading.Thread(target=_shutdown, daemon=True).start()
            return
        self._json(404, {"error": "not_found"})

    def _api(self, path: str, params: dict):
        run_ref = params.get("run") or None
        if path == "/api/version":
            self._json(200, {"version": core.PLUGIN_VERSION, "schema": core.SCHEMA_VERSION})
            return
        if path == "/api/doctor":
            self._json(200, core.doctor())
            return
        if path == "/api/runs":
            payload = core.list_runs(params.get("operator"))
            payload["dashboard"] = dashboard_status()
            self._json(200, payload)
            return
        if path == "/api/operators":
            distribution = core.resolve_distribution()
            self._json(200, {
                "distribution": str(distribution) if distribution else None,
                "rows": core.operator_rows(distribution),
            })
            return
        if path == "/api/state":
            self._json(200, core.state_summary(run_ref))
            return
        if path == "/api/operator":
            operator = params.get("operator")
            if not operator:
                raise core.KdaError("缺少 operator")
            self._json(200, core.operator_detail(core.resolve_distribution(), operator))
            return
        if path == "/api/history":
            operator = params.get("operator")
            if not operator:
                entry = core.resolve_run(run_ref)
                operator = entry.get("operator")
            limit = int(params.get("limit") or 0)
            self._json(200, core.operator_history(operator, limit=limit))
            return
        if path == "/api/overview":
            self._json(200, core.overview())
            return
        if path == "/api/devices":
            self._json(200, core.device_overview())
            return
        if path == "/api/source":
            self._json(200, core.source_text(run_ref, params.get("sha") or None))
            return
        if path == "/api/diff":
            if not params.get("round"):
                raise core.KdaError("缺少 round")
            self._json(200, core.round_diff(run_ref, params["round"]))
            return
        if path == "/api/jobs":
            self._json(200, core.job_action("list", run_reference=run_ref))
            return
        if path == "/api/joblog":
            job_id = params.get("job")
            if not job_id:
                raise core.KdaError("缺少 job")
            jobs = [job for job in core.load_jobs() if job.get("id") == job_id]
            if not jobs:
                raise core.KdaError("未找到作业")
            job = core.refresh_job(jobs[-1])
            if run_ref:
                entry = core.resolve_run(run_ref)
                if job.get("run_id") != entry.get("id"):
                    raise core.KdaError("作业不属于该运行")
            log = Path(job.get("log", ""))
            tail = ""
            if log.is_file():
                with log.open("rb") as handle:
                    handle.seek(max(0, log.stat().st_size - 40000))
                    tail = handle.read().decode("utf8", "replace")
            self._json(200, {"job": job, "log_tail": tail})
            return
        raise core.KdaError("未知 API：" + path)


def _shutdown():
    global _server, _identity
    server = _server
    if server is not None:
        server.shutdown()
        server.server_close()
    _server = None
    if _identity and _identity.get("pid") == os.getpid():
        try:
            state_file().unlink(missing_ok=True)
        except OSError:
            pass
    _identity = None


def _cleanup():
    try:
        state = read_state()
        if state and state.get("pid") == os.getpid():
            state_file().unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


atexit.register(_cleanup)


def ensure(start: bool = True) -> dict:
    """返回已运行 dashboard；必要时在当前 MCP 进程内启动。"""
    global _server, _server_thread, _identity
    current = dashboard_status()
    if current.get("running"):
        return current
    state = read_state()
    if state and state.get("pid") != os.getpid() and core.pid_alive(int(state.get("pid") or 0)):
        # 进程仍在但健康检查失败：等一次短暂重试，避免与启动中的实例竞争端口。
        time.sleep(0.4)
        current = dashboard_status()
        if current.get("running"):
            return current
    if not start:
        return {"running": False}
    with _start_lock:
        current = dashboard_status()
        if current.get("running"):
            return current
        port = int(os.environ.get("KDA_DASHBOARD_PORT") or 0)
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        httpd.daemon_threads = True
        token = os.environ.get("KDA_DASHBOARD_TOKEN") or secrets.token_urlsafe(24)
        actual = int(httpd.server_address[1])
        identity = {
            "schema": STATE_SCHEMA,
            "pid": os.getpid(),
            "port": actual,
            "token": token,
            "url": f"http://127.0.0.1:{actual}/?token={token}",
            "started_at": core.utcnow(),
            "version": core.PLUGIN_VERSION,
        }
        _identity = identity
        _server = httpd
        _server_thread = threading.Thread(target=httpd.serve_forever, name="kda-dashboard", daemon=True)
        _server_thread.start()
        core.write_json(state_file(), identity)
        core.log_line(f"dashboard started on {actual}")
        return {
            "running": True,
            "url": identity["url"],
            "port": actual,
            "pid": os.getpid(),
            "started_at": identity["started_at"],
        }


def stop() -> dict:
    import urllib.request
    current = dashboard_status()
    if not current.get("running"):
        return {"running": False, "detail": "dashboard 未运行"}
    state = read_state() or {}
    token = state.get("token") or (_identity or {}).get("token") or ""
    request = urllib.request.Request(
        f"http://127.0.0.1:{int(state.get('port') or current.get('port'))}/api/shutdown",
        data=b"",
        method="POST",
        headers={"X-KDA-Token": token},
    )
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            response.read()
    except Exception as error:  # noqa: BLE001
        core.log_line(f"dashboard stop failed: {error}")
    for _ in range(20):
        if not dashboard_status().get("running"):
            break
        time.sleep(0.1)
    if read_state() and not dashboard_status().get("running"):
        try:
            state_file().unlink(missing_ok=True)
        except OSError:
            pass
    return {"running": False}
