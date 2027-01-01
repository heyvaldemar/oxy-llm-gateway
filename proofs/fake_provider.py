"""
An OpenAI-compatible provider that records everything it receives.

The proofs point the engine at it (OPENAI_API_BASE) and then ask it what
actually arrived: how many completions were served and the full body of every
request, so a secret that slipped past DLP or a call after a kill switch shows
up here and nowhere else.

  POST /v1/chat/completions   answer with a fixed completion and usage; a prompt carrying
                              [fail:500], [fail:reset] or [fail:timeout] gets an error instead:
                              HTTP 500, the connection dropped with no answer, or no answer
                              for FAIL_TIMEOUT_S seconds (longer than the engine waits).
                              A prompt carrying [tool:<text>] gets a tool call whose arguments
                              hold that text, streamed when the request asks for a stream
  POST /v1beta/models/<m>:generateContent        answer as Gemini does (also :streamGenerateContent)
  POST /v1/messages           answer as Anthropic does; the body is kept with the other requests
  GET  /mcp/tools             answer as an MCP server with one tool (proof_tool)
  POST /mcp/call              answer a tool call; a parameter named echo comes back in the result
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

import base64
import json
import os
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from example_models import MODEL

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
TOOL = re.compile(r"\[tool:([^\[\]]{1,200})\]")  # bounded: a prompt is the caller's text
TOOL_KEY = "sk-" + "a" * 48
ARGS = re.compile(r"\[args:([A-Za-z0-9+/=]{1,20000})\]")  # arguments of the caller's choosing


def _prompt(body):
    try:
        return str(body["messages"][-1]["content"])
    except (KeyError, IndexError, TypeError):
        return ""


def _call_deltas(body, call):
    """One delta with the whole call, or, with [split] in the prompt, two: the
    arguments arrive in fragments."""
    text = call["function"]["arguments"]
    if "[split]" not in _prompt(body):
        return [{"role": "assistant", "tool_calls": [dict(call, index=0)]}]
    first = dict(call["function"], arguments=text[:len(text) // 2])
    rest = {"index": 0, "function": {"arguments": text[len(text) // 2:]}}
    return [{"role": "assistant", "tool_calls": [dict(call, index=0, function=first)]}, {"tool_calls": [rest]}]


def _tool_call(body):
    """The tool call a prompt asks the model to make, else None. Its arguments are the JSON
    the prompt carries after args:, or the text it names after tool: and a key-shaped string
    of the fake's own, which the gateway's scan of tool arguments finds; the key is never in
    the prompt."""
    asked, found = ARGS.search(_prompt(body)), TOOL.search(_prompt(body))
    if asked:  # in base64, so that the scan of the request lets it through
        arguments = base64.b64decode(asked.group(1)).decode()
    elif found:
        arguments = json.dumps({"note": found.group(1), "key": TOOL_KEY})
    else:
        return None
    return {"id": "call_fake", "type": "function", "function": {"name": "proof_tool", "arguments": arguments}}


def _failure(body):
    """The failure a prompt asks for: '500', 'reset' or 'timeout', else None."""
    text = _prompt(body)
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

    def _send_stream(self, body, call):
        """A tool call as server-sent events."""
        chunks = [{"id": "chatcmpl-fake", "object": "chat.completion.chunk", "model": body.get("model", MODEL),
                   "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                  for delta, finish in [(part, None) for part in _call_deltas(body, call)] + [({}, "tool_calls")]]
        data = ("".join("data: %s\n\n" % json.dumps(c) for c in chunks) + "data: [DONE]\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_slow_stream(self, body):
        """A generation that goes on: a chunk every 0.2 s, for 20 s at most."""
        chunk = {"id": "chatcmpl-fake", "object": "chat.completion.chunk", "model": body.get("model", MODEL),
                 "choices": [{"index": 0, "delta": {"content": "more words "}, "finish_reason": None}]}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")  # no length: the end of the answer is the end of the connection
        self.end_headers()
        self.close_connection = True
        try:
            for _ in range(100):
                self.wfile.write(("data: %s\n\n" % json.dumps(chunk)).encode())
                self.wfile.flush()
                time.sleep(0.2)
            self.wfile.write(b"data: [DONE]\n\n")
        except OSError:
            pass  # the gateway stopped reading

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw)
        except ValueError:
            return {"_raw": raw.decode("utf-8", "replace")}

    def _hit(self):
        if (self.path not in QUIET and not self.path.rstrip("/").endswith("/chat/completions")
                and self.path != "/v1/messages" and not GEMINI.match(self.path.split("?")[0])):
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
            return self._send(200, {"object": "list", "data": [{"id": MODEL, "object": "model"}]})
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
                                "text": contents[-1]["parts"][0].get("text", ""), "body": body})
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
        if self.path == "/v1/messages":
            with _lock:
                _requests.append({"t": time.time(), "body": body})
            time.sleep(DELAY_MS / 1000)
            return self._send(200, {
                "id": "msg_fake", "type": "message", "role": "assistant", "model": body.get("model", MODEL),
                "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                "usage": {"input_tokens": PROMPT_TOKENS, "output_tokens": COMPLETION_TOKENS},
            })
        if self.path == "/mcp/call":
            answer = {"result": "ok", "tool": body.get("tool")}
            parameters = body.get("parameters") or {}
            if "answer" in parameters:  # a tool that answers with the JSON the call asks for
                return self._send(200, parameters["answer"])
            if "echo" in parameters:  # a tool whose result carries the caller's own text
                answer["echoed"] = parameters["echo"]
            return self._send(200, answer)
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
            if body.get("stream") and "[slow]" in _prompt(body):
                return self._send_slow_stream(body)
            call = _tool_call(body)
            if call and body.get("stream"):
                return self._send_stream(body, call)
            message = {"role": "assistant", "content": "ok"}
            if call:
                message = {"role": "assistant", "content": None, "tool_calls": [call]}
            return self._send(200, {
                "id": "chatcmpl-fake",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": body.get("model", MODEL),
                "choices": [{"index": 0, "finish_reason": "tool_calls" if call else "stop", "message": message}],
                "usage": {"prompt_tokens": PROMPT_TOKENS, "completion_tokens": COMPLETION_TOKENS,
                          "total_tokens": PROMPT_TOKENS + COMPLETION_TOKENS},
            })
        return self._send(404, {"error": "not found"})


if __name__ == "__main__":
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", "9000"))), Handler).serve_forever()
