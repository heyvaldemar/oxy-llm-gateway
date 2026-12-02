"""
An OpenAI-compatible provider that records everything it receives.

The proofs point the engine at it (OPENAI_API_BASE) and then ask it what
actually arrived: how many completions were served and the full body of every
request, so a secret that slipped past DLP or a call after a kill switch shows
up here and nowhere else.

  POST /v1/chat/completions   answer with a fixed completion and usage; a prompt carrying
                              [fail:500], [fail:reset] or [fail:timeout] gets an error instead:
                              HTTP 500, the connection dropped with no answer, or no answer
                              for FAIL_TIMEOUT_S seconds (longer than the engine waits)
  POST /v1beta/models/<m>:generateContent        answer as Gemini does (also :streamGenerateContent)
  GET  /mcp/tools             answer as an MCP server with one tool (proof_tool)
  POST /mcp/call              answer a tool call
  GET  /_stats                {"count": N}
  GET  /_requests             [{"t": unix_time, "body": {...}}, ...]
  GET  /_gemini               every Gemini request: [{"t", "path", "key", "text"}, ...]; "key" is the
                              x-goog-api-key header it came with
  GET  /_hits                 every other request: [{"t", "method", "path", "host"}, ...]
  POST /_reset                forget everything

The same container answers as fake-provider and as mcp-allowed (a network alias,
the one name the proofs' MCP_ALLOWED_HOSTS lets in): what reached it under which
name is in /_hits, so a request the engine should never have sent shows up there.

Usage per completion is fixed (PROMPT_TOKENS, COMPLETION_TOKENS) and matches
what the engine reserves for a one-message request, so the money a completion
really costs equals the money the gateway set aside for it. A small delay
(DELAY_MS) keeps concurrent requests in flight together.
"""

import json
import os
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROMPT_TOKENS = int(os.getenv("PROMPT_TOKENS", "1500"))
COMPLETION_TOKENS = int(os.getenv("COMPLETION_TOKENS", "2000"))
DELAY_MS = int(os.getenv("DELAY_MS", "50"))
FAIL_TIMEOUT_S = int(os.getenv("FAIL_TIMEOUT_S", "75"))

_lock = threading.Lock()
_requests = []
_gemini = []
_hits = []
QUIET = ("/_stats", "/_requests", "/_gemini", "/_hits", "/_reset", "/", "/health", "/v1/models")
GEMINI = re.compile(r"^/v1beta/models/[^/:?]+:(generateContent|streamGenerateContent)$")


def _failure(body):
    """The failure a prompt asks for: '500', 'reset' or 'timeout', else None."""
    try:
        text = str(body["messages"][-1]["content"])
    except (KeyError, IndexError, TypeError):
        return None
    for mode in ("500", "reset", "timeout"):
        if "[fail:%s]" % mode in text:
            return mode
    return None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw)
        except ValueError:
            return {"_raw": raw.decode("utf-8", "replace")}

    def _hit(self):
        if (self.path not in QUIET and not self.path.rstrip("/").endswith("/chat/completions")
                and not GEMINI.match(self.path.split("?")[0])):
            with _lock:
                _hits.append({"t": time.time(), "method": self.command, "path": self.path,
                              "host": self.headers.get("Host", "")})

    def do_GET(self):
        self._hit()
        if self.path == "/_stats":
            with _lock:
                return self._send(200, {"count": len(_requests)})
        if self.path == "/_requests":
            with _lock:
                return self._send(200, list(_requests))
        if self.path == "/_gemini":
            with _lock:
                return self._send(200, list(_gemini))
        if self.path == "/_hits":
            with _lock:
                return self._send(200, list(_hits))
        if self.path == "/mcp/tools":
            return self._send(200, {"tools": [{"name": "proof_tool", "description": "answers ok",
                                               "inputSchema": {"type": "object"}}]})
        if self.path in ("/", "/health", "/v1/models"):
            return self._send(200, {"object": "list", "data": [{"id": "gpt-4o-mini", "object": "model"}]})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        body = self._body()
        self._hit()
        if self.path == "/_reset":
            with _lock:
                _requests.clear()
                _gemini.clear()
                _hits.clear()
            return self._send(200, {"count": 0})
        route = GEMINI.match(self.path.split("?")[0])
        if route:
            contents = body.get("contents") or [{"parts": [{"text": ""}]}]
            with _lock:
                _gemini.append({"t": time.time(), "path": self.path, "key": self.headers.get("x-goog-api-key"),
                                "text": contents[-1]["parts"][0].get("text", "")})
            time.sleep(DELAY_MS / 1000)
            answer = {
                "candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": PROMPT_TOKENS, "candidatesTokenCount": COMPLETION_TOKENS,
                                  "totalTokenCount": PROMPT_TOKENS + COMPLETION_TOKENS},
            }
            if route.group(1) == "generateContent":
                return self._send(200, answer)
            data = ("data: %s\r\n\r\n" % json.dumps(answer)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path == "/mcp/call":
            return self._send(200, {"result": "ok", "tool": body.get("tool")})
        if self.path.rstrip("/").endswith("/chat/completions"):
            with _lock:
                _requests.append({"t": time.time(), "body": body})
            time.sleep(DELAY_MS / 1000)
            failure = _failure(body)
            if failure == "500":
                return self._send(500, {"error": {"message": "the fake failed this request", "type": "server_error"}})
            if failure == "reset":
                # No answer at all: the connection is shut under the client.
                self.close_connection = True
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return
            if failure == "timeout":
                # Longer than the engine waits for a provider; then drop the connection.
                time.sleep(FAIL_TIMEOUT_S)
                self.close_connection = True
                return
            return self._send(200, {
                "id": "chatcmpl-fake",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": body.get("model", "gpt-4o-mini"),
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": PROMPT_TOKENS, "completion_tokens": COMPLETION_TOKENS,
                          "total_tokens": PROMPT_TOKENS + COMPLETION_TOKENS},
            })
        return self._send(404, {"error": "not found"})


if __name__ == "__main__":
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", "9000"))), Handler).serve_forever()
