"""Behaves like llama-server, without a model. Files in the working directory make it fail."""

import http.server
import json
import os
import sys
import time

args = sys.argv[1:]


def option(name, default=None):
    return args[args.index(name) + 1] if name in args else default


if "--version" in args:
    print("version: stub")
    sys.exit()
if "--list-devices" in args:
    print("Available devices:")
    print("  (none)" if os.path.exists("no-vulkan") else "  Vulkan0: Stub GPU")
    sys.exit()
vulkan = option("--device") == "Vulkan0"
print("stub mode:", "vulkan" if vulkan else "cpu", flush=True)
if vulkan:
    if os.path.exists("/dev/dri/renderD128"):
        os.close(os.open("/dev/dri/renderD128", os.O_RDWR))
        print("stub opened the render node", flush=True)
    if os.path.exists("vulkan-crash"):
        sys.exit("stub: device lost")
# Like llama-server: without the option, everyone may ask.
key_file = option("--api-key-file")
key = open(key_file).read().strip() if key_file else None


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def answer(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.answer(200, {"status": "ok"})

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if key is not None and self.headers["Authorization"] != "Bearer " + key:
            self.answer(401, {"error": "unauthorized"})
            return
        if os.path.exists("no-answers"):
            self.answer(500, {"error": "broken"})
            return
        print("stub request:", json.dumps(request), flush=True)
        text = request["messages"][-1]["content"].capitalize()
        self.answer(200, {"choices": [{"finish_reason": "stop", "message": {"content": text}}]})


address = (option("--host", "127.0.0.1"), int(option("--port", "8080")))
while True:
    try:
        http.server.ThreadingHTTPServer(address, Handler).serve_forever()
    except OSError:  # the port is taken
        if not os.path.exists("wait-for-port"):
            raise
        time.sleep(0.5)
