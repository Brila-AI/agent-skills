#!/usr/bin/env python3
"""Run brila_generate.py from create to the Markdown file, on every operating system.

    python3 .github/scripts/smoke_generate.py

A loopback server plays the API. The business name, the export and the paths hold spaces and
non-Latin text, which is where Windows differs. No network.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "skills" / "brila-generate-site" / "scripts" / "brila_generate.py"
NAME = "Кофейня Ünal ☕"
MARKDOWN = f"# {NAME}\n\n> Très bon — Zoë\n"
SOURCE = "https://maps.app.goo.gl/abc123"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

failures = []
creates = []


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'' if ok else ' — ' + detail}")
    if not ok:
        failures.append(name)


class Api(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body, content_type="application/json; charset=utf-8"):
        data = (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        creates.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.reply(202, {"id": "g1", "status": "queue"})

    def do_GET(self):
        path = urlsplit(self.path).path.replace("/api/public/v1", "")
        if self.headers.get("Api-Key") != "test_key":
            return self.reply(401, {"type": "INVALID_API_KEY"})
        if path == "/sites/g1/export":
            return self.reply(200, MARKDOWN, "text/markdown; charset=utf-8")
        replies = {"/generations/g1": {"id": "g1", "status": "ready"},
                   "/sites/g1": {"name": NAME, "site_name": "kofeinya-unal",
                                 "site_url": "https://kofeinya-unal.brila.ai"}}
        body = replies.get(path)
        return self.reply(200 if body else 404, body or {"type": "NOT_FOUND"})


def run(args, project):
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(project))
    for variable in ("BRILA_API_KEY", "BRILA_API_KEY_FILE", "BRILA_API_BASE"):
        env.pop(variable, None)
    result = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                            encoding="utf-8", timeout=60, env=env, cwd=project)
    lines = result.stdout.strip().splitlines()
    return result, json.loads(lines[-1]) if lines else {}


server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_address[1]}"

with tempfile.TemporaryDirectory() as tmp:
    project = Path(tmp) / "my project ü"
    project.mkdir()
    key_file = project / "api key.txt"
    key_file.write_text("test_key\n", encoding="utf-8")
    common = ["--base", BASE, "--api-key-file", str(key_file), "--poll-interval", "1"]

    result, done = run([SOURCE, *common], project)
    exported = project / "kofeinya-unal.md"
    check("generate: creates, polls and reports done",
          result.returncode == 0 and done.get("event") == "done" and done.get("name") == NAME,
          result.stdout + result.stderr)
    check("generate: sends the business URL", creates == [{"source_url": SOURCE}], str(creates))
    check("generate: writes UTF-8 with LF line endings",
          exported.is_file() and exported.read_bytes() == MARKDOWN.encode("utf-8"),
          result.stdout)

    creates.clear()
    result, done = run(["--resume", "g1", "--md-out", str(project / "копия.md"), *common], project)
    check("resume: exports to a non-Latin path without a new generation",
          done.get("event") == "done" and not creates
          and (project / "копия.md").read_text(encoding="utf-8") == MARKDOWN,
          result.stdout + result.stderr)

    # The server chooses the default file name, so it must not be able to replace the user's file.
    exported.write_text("my own notes\n", encoding="utf-8")
    result, done = run(["--resume", "g1", *common], project)
    check("export: the default name never replaces an existing file",
          exported.read_text(encoding="utf-8") == "my own notes\n"
          and Path(done.get("markdown_path", "")).name == "kofeinya-unal-2.md",
          result.stdout + result.stderr)
    result, done = run(["--resume", "g1", *common], project)
    check("export: an identical export is written to the same file again",
          Path(done.get("markdown_path", "")).name == "kofeinya-unal-2.md"
          and not (project / "kofeinya-unal-3.md").exists(), result.stdout + result.stderr)

server.shutdown()
print()
print(f"{len(failures)} failure(s)" if failures else "ALL CHECKS PASSED")
sys.exit(1 if failures else 0)
