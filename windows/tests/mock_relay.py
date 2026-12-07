"""A small stand-in for the relay: same WebSocket and /devices behaviour, no audio.

It listens on 127.0.0.1 with a free port, checks the token query, records what
each client sent, can send frames such as speaker notices, and can close
connections with a chosen code.
"""
import asyncio
import hmac
import json
import threading
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import serve

TOKEN = "test-token-123"


class MockRelay:
    def __init__(self, token=TOKEN, devices=None, close_code=None, close_delay=0.0, require_cf=None,
                 devices_body=None, hello="relay", name="Test relay"):
        self.token = token
        self.devices = devices if devices is not None else []
        self.devices_body = devices_body  # raw body to send instead of the JSON list
        # How GET /hello answers: "relay" as the relay does, with a proof when given a nonce;
        # "noproof", "wrongproof" and "otherhost" (a proof made for another host:port) are lookalikes
        # that say hello but fail the check; "old" does not know /hello (the WebSocket server's 426);
        # anything else is sent as the body.
        self.hello = hello
        self.name = name
        self.hellos = []  # (path, Host header) of every GET /hello
        self.close_code = close_code      # close every client with this code right away
        self.close_delay = close_delay
        self.require_cf = require_cf      # (id, secret) the client must send, or None
        self.connections = []             # one dict per WebSocket client
        self.device_requests = []         # one dict per GET /devices
        self.port = None
        self._sockets = []
        self._loop = None
        self._stopped = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    @property
    def total_bytes(self):
        return sum(c["bytes"] for c in self.connections)

    def start(self):
        ready = threading.Event()
        self._ready = ready
        self._thread.start()
        assert ready.wait(5), "mock relay did not start"
        return self

    def stop(self):
        if self._loop:
            self._loop.call_soon_threadsafe(self._stopped.set)
            self._thread.join(5)

    def drop_all(self):
        """Close every connected client with a code that is not special."""
        for ws in list(self._sockets):
            asyncio.run_coroutine_threadsafe(ws.close(1001), self._loop)

    def send_all(self, message):
        """Send one frame (str: text, bytes: binary) to every connected client."""
        assert self._sockets, "no client connected"
        for ws in list(self._sockets):
            asyncio.run_coroutine_threadsafe(ws.send(message), self._loop).result(5)

    def send_speakers(self, taken=(), unreachable=(), outside=()):
        """The relay's speaker notice. Like the relay, "outside" is only sent when it has names."""
        notice = {"type": "speakers", "taken": list(taken), "unreachable": list(unreachable)}
        if outside:
            notice["outside"] = list(outside)
        self.send_all(json.dumps(notice))

    def _cf_ok(self, headers):
        if self.require_cf is None:
            return True
        return (headers.get("CF-Access-Client-Id"), headers.get("CF-Access-Client-Secret")) == self.require_cf

    def _run(self):
        asyncio.run(self._main())

    async def _main(self):
        self._loop = asyncio.get_running_loop()
        self._stopped = asyncio.Event()
        async with serve(self._handler, "127.0.0.1", 0, process_request=self._process_request,
                         close_timeout=1) as server:
            self.port = server.sockets[0].getsockname()[1]
            self._ready.set()
            await self._stopped.wait()

    def _process_request(self, connection, request):
        parts = urlsplit(request.path)
        if parts.path == "/hello" and self.hello != "old":
            self.hellos.append((request.path, request.headers.get("Host")))
            if self.hello in ("relay", "noproof", "wrongproof", "otherhost"):
                hello = {"app": "soundripple", "kind": "relay", "protocol": 1, "name": self.name}
                nonce = (parse_qs(parts.query).get("nonce") or [""])[0]
                host = request.headers.get("Host", "")
                if self.hello == "otherhost":
                    host = "10.9.9.9:1"
                if nonce and self.hello != "noproof":
                    key = self.token if self.hello != "wrongproof" else "not-the-token"
                    hello["proof"] = hmac.new(key.encode(), f"{nonce}|{host}".encode(), "sha256").hexdigest()
                body = json.dumps(hello)
            else:
                body = self.hello
            return connection.respond(HTTPStatus.OK, body)
        if parts.path != "/devices":
            return None
        query = parse_qs(parts.query)
        self.device_requests.append({"query": query, "headers": dict(request.headers.raw_items())})
        if not self._cf_ok(request.headers):
            return connection.respond(HTTPStatus.FORBIDDEN, "cloudflare access\n")
        if (query.get("token") or [""])[0] != self.token:
            return connection.respond(HTTPStatus.UNAUTHORIZED, "bad token\n")
        body = self.devices_body if self.devices_body is not None else json.dumps(self.devices)
        response = connection.respond(HTTPStatus.OK, body)
        response.headers["Content-Type"] = "application/json"
        return response

    async def _handler(self, ws):
        parts = urlsplit(ws.request.path)
        query = parse_qs(parts.query)
        record = {"query": query, "headers": dict(ws.request.headers.raw_items()), "bytes": 0, "texts": []}
        self.connections.append(record)
        if (query.get("token") or [""])[0] != self.token:
            await ws.close(4401, "bad token")
            return
        if self.close_code is not None:
            await asyncio.sleep(self.close_delay)
            await ws.close(self.close_code, "test")
            return
        self._sockets.append(ws)
        try:
            async for message in ws:
                if isinstance(message, bytes):
                    record["bytes"] += len(message)
                else:
                    record["texts"].append(message)
        except Exception:
            pass
        finally:
            self._sockets.remove(ws)
