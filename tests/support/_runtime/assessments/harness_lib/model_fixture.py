"""Local ordinary/SSE model fixture with request capture."""

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


@contextmanager
def local_model(responses):
    """Capture actual HTTP requests; return ordinary JSON or SSE responses."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            index = len(requests)
            requests.append(
                {
                    "body": body,
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                }
            )
            record = (
                responses[index] if index < len(responses) else {"http_status": 500}
            )
            status = record.get("http_status", 200)
            if status != 200:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error":{"message":"fixture provider failure"}}')
                return
            self.send_response(200)
            streaming = bool(body.get("stream"))
            self.send_header(
                "Content-Type", "text/event-stream" if streaming else "application/json"
            )
            self.end_headers()
            usage = record.get("usage")
            if usage is not None:
                usage = {**usage, "total_tokens": sum(usage.values())}
            content = record.get("content", "")
            if not streaming:
                value = {
                    "id": "fixture-response",
                    "object": "chat.completion",
                    "created": 0,
                    "model": body.get("model"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": content},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": usage,
                }
                self.wfile.write(json.dumps(value).encode())
                return
            fragments = record.get("chunks", [content])
            for fragment in fragments:
                self._event(
                    {
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": fragment},
                                "finish_reason": None,
                            }
                        ]
                    }
                )
            self._event(
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            )
            if usage is not None:
                self._event({"choices": [], "usage": usage})
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

        def _event(self, value):
            value.update(
                id="fixture-response", object="chat.completion.chunk", created=0
            )
            self.wfile.write(("data: " + json.dumps(value) + "\n\n").encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", requests
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
