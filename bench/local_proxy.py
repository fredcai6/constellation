"""A pass-through to a local llama.cpp server that a chat template will accept.

    python3 -m bench.local_proxy <port> [upstream]

Claude Code's Messages requests carry a `system`-role message inside the
message list (its reminders), and Qwen's chat template refuses any system
message that is not first. This proxy folds each such message into the user
turn around it, merges turns that end up adjacent with the same role, names
the local model, and streams the reply back unchanged. Nothing else is
altered, so the session is the same one the hosted model would have had.
"""
import http.server, json, sys, urllib.error, urllib.request

UPSTREAM = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8005"
MODEL = "qwen-27b"


def _blocks(content):
    return content if isinstance(content, list) else [{"type": "text", "text": str(content)}]


def fold(body):
    """`body` with every in-list system message made part of a user turn."""
    out = []
    for m in body.get("messages", []):
        role = "user" if m.get("role") == "system" else m.get("role")
        blocks = _blocks(m.get("content", ""))
        if out and out[-1]["role"] == role:
            out[-1]["content"] = _blocks(out[-1]["content"]) + blocks
        else:
            out.append({**m, "role": role, "content": blocks})
    body["messages"] = out
    body["model"] = MODEL
    # Hosted-only request fields the local server has no use for.
    for key in ("context_management", "output_config", "metadata"):
        body.pop(key, None)
    return body


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("content-length", 0)))
        try:
            data = json.dumps(fold(json.loads(raw))).encode() if self.path.startswith("/v1/messages") else raw
        except ValueError:
            data = raw
        req = urllib.request.Request(UPSTREAM + self.path.split("?")[0], data=data, method="POST",
                                     headers={"content-type": "application/json"})
        try:
            up = urllib.request.urlopen(req, timeout=3600)
        except urllib.error.HTTPError as e:
            up = e
        self.send_response(up.status if hasattr(up, "status") else up.code)
        self.send_header("content-type", up.headers.get("content-type", "application/json"))
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        while True:
            chunk = up.read1(65536) if hasattr(up, "read1") else up.read(65536)
            if not chunk:
                break
            self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")

    def do_GET(self):
        self.send_response(200)
        self.send_header("content-type", "application/json")
        body = json.dumps({"data": [{"id": MODEL, "type": "model"}]}).encode()
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
