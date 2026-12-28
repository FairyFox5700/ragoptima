"""A real local HTTP server for connector tests (no mocks of the HTTP stack).

Handlers receive a :class:`Recorded` request and return a :class:`Reply`. Every request is
recorded so tests can assert the exact wire format (method, path, query, headers, JSON body).
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit


@dataclass
class Recorded:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    body: bytes
    client: str = ""

    @property
    def json(self) -> Any:
        return json.loads(self.body.decode()) if self.body else None


@dataclass
class Reply:
    status: int = 200
    body: Any = None  # dict/list -> JSON; bytes/str sent as-is
    headers: dict[str, str] = field(default_factory=dict)
    delay: float = 0.0  # sleep before answering
    drip_interval: float = 0.0  # send body byte-chunks slowly
    drip_chunk: int = 16
    no_content_length: bool = False
    content_type: str | None = "application/json"


Handler = Callable[[Recorded], Reply]


class LocalServer:
    def __init__(self, handler: Handler | None = None) -> None:
        self.handler: Handler = handler or (lambda r: Reply(body={}))
        self.requests: list[Recorded] = []
        self._lock = threading.Lock()
        outer = self

        class _H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a: Any) -> None:  # silence
                return

            def _handle(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                parts = urlsplit(self.path)
                rec = Recorded(self.command, parts.path, parse_qs(parts.query),
                               {k.lower(): v for k, v in self.headers.items()}, body,
                               self.client_address[0])
                with outer._lock:
                    outer.requests.append(rec)
                reply = outer.handler(rec)
                if reply.delay:
                    time.sleep(reply.delay)
                payload: bytes
                if reply.body is None:
                    payload = b""
                elif isinstance(reply.body, bytes):
                    payload = reply.body
                elif isinstance(reply.body, str):
                    payload = reply.body.encode()
                else:
                    payload = json.dumps(reply.body).encode()
                try:
                    self.send_response(reply.status)
                    if reply.content_type:
                        self.send_header("Content-Type", reply.content_type)
                    for k, v in reply.headers.items():
                        self.send_header(k, v)
                    if reply.no_content_length:
                        self.send_header("Connection", "close")
                        self.close_connection = True
                    else:
                        self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    if self.command == "HEAD":
                        return
                    if reply.drip_interval:
                        for i in range(0, len(payload), reply.drip_chunk):
                            self.wfile.write(payload[i:i + reply.drip_chunk])
                            self.wfile.flush()
                            time.sleep(reply.drip_interval)
                    else:
                        self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            do_GET = do_POST = do_PUT = do_HEAD = _handle  # noqa: N815

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        self._srv.daemon_threads = True
        self.port = self._srv.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def start(self) -> LocalServer:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()

    def by_path(self, path: str) -> list[Recorded]:
        return [r for r in self.requests if r.path == path]
