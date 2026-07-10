import json
import logging
import os
import socket
import threading
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

BUFFER_SIZE = 4096


class IPCServer:
    """Unix socket server for receiving CLI commands."""

    def __init__(self, socket_path: Path, handler: Callable[[dict], dict]):
        self._socket_path = socket_path
        self._handler = handler
        self._server: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._running = False

    def start(self):
        self._socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self._socket_path.exists():
            self._socket_path.unlink()

        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(str(self._socket_path))
        self._server.listen(5)
        self._server.settimeout(1.0)
        self._running = True

        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()
        log.info("IPC server listening on %s", self._socket_path)

    def _accept_loop(self):
        while self._running:
            try:
                conn, _ = self._server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                data = conn.recv(BUFFER_SIZE)
                if data:
                    request = json.loads(data.decode())
                    response = self._handler(request)
                    conn.sendall(json.dumps(response).encode())
            except Exception as e:
                log.error("IPC handler error: %s", e)
                try:
                    conn.sendall(json.dumps({"error": str(e)}).encode())
                except Exception:
                    pass
            finally:
                conn.close()

    def stop(self):
        self._running = False
        if self._server:
            self._server.close()
            self._server = None
        if self._socket_path.exists():
            self._socket_path.unlink()
        log.info("IPC server stopped")


def send_command(socket_path: Path, cmd: str, **kwargs) -> dict:
    """Send a command to the daemon via Unix socket."""
    msg = {"cmd": cmd, **kwargs}

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(str(socket_path))
        sock.sendall(json.dumps(msg).encode())
        sock.settimeout(10.0)
        data = sock.recv(BUFFER_SIZE)
        return json.loads(data.decode())
    except FileNotFoundError:
        return {"error": "Daemon not running (socket not found)"}
    except ConnectionRefusedError:
        return {"error": "Daemon not running (connection refused)"}
    except socket.timeout:
        return {"error": "Daemon did not respond in time"}
    finally:
        sock.close()


def is_daemon_running(socket_path: Path) -> bool:
    """Check if the daemon is running by probing the socket."""
    try:
        resp = send_command(socket_path, "status")
        return "error" not in resp
    except Exception:
        return False
