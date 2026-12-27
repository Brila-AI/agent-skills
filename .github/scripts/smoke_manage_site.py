#!/usr/bin/env python3
"""Check manage_site.py: what it sends, and that no site content reaches stdout.

    python3 .github/scripts/smoke_manage_site.py

The script runs against a loopback server whose every text value carries a marker. No network.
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
SCRIPTS = REPO / "skills" / "brila-generate-site" / "scripts"
EDIT = SCRIPTS / "manage_site.py"
MARK = "SITE-TEXT"
# Marks text that the business's customers wrote. No command may print it.
CUSTOMER = "CUSTOMER-TEXT"
QUOTES = {
    "$schema": {"properties": {"title": {"type": "string"}, "items": {"type": "array"}}},
    "_meta": {"template": CUSTOMER},
    "thinking": {"top_quotes": [CUSTOMER]},
    "title": "Why people come back",
    "items": [{"title": "Fast service", "description": "Ready in minutes",
               "quote": {"text": CUSTOMER, "author": CUSTOMER, "avatar": CUSTOMER}},
              {"name": "Tacos", "review": CUSTOMER, "somethingNew": CUSTOMER}],
}
SECTION = {
    "$schema": {"properties": {
        "headline": {"type": "string", "maxLength": 60, "description": f"{MARK} description"},
        "items": {"type": "array", "maxItems": 6}}},
    "_meta": {"template": "t"},
    "headline": f"{MARK} old headline",
    "items": [{"title": f"{MARK} first"}, {"title": f"{MARK} second"}],
}
# The API replaces a section with what it receives, so every write must carry every field.
FULL = {key: value for key, value in SECTION.items() if key not in ("$schema", "_meta")}
CDN_URL = "https://cdn.example/a.png"
# Sites that have no live URL yet: the name is what --confirm repeats. It comes from a business
# listing and ends up on a command line, so it carries characters a shell would act on.
DRAFT_NAME = 'Joe\'s "Best" $(id) `Café`!'
DRAFT_SHOWN = "Joe's Best (id) Café"
UNPUBLISHED = {
    "d1": {"name": DRAFT_NAME, "site_url": None},
    "d2": {"name": "", "site_url": None},
}
MIXED_URL = "https://Shop.brila.ai/Menu-1"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

failures = []
writes = []


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'' if ok else ' — ' + detail}")
    if not ok:
        failures.append(name)


class Api(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body):
        data = (body if isinstance(body, str) else json.dumps(body)).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def route(self):
        return urlsplit(self.path).path.replace("/api/public/v1", "")

    def do_GET(self):
        replies = {
            "/sites/g1/sections": {"sections": ["hero", "advantages"]},
            "/sites/g1/sections/hero": {"name": "hero", "disabled": False, "data": SECTION},
            "/sites/g1/sections/advantages": {"name": "advantages", "data": QUOTES},
            "/sites/g1": {"name": "Mock", "site_name": "mock", "site_url": "https://mock.brila.ai"},
            "/sites": {"total": 4, "sites": [
                {"id": "g1", "name": f"{MARK} name", "description": f"{MARK} description",
                 "site_url": "https://mock.brila.ai"},
                {"id": "u1", "name": f"{MARK} name", "site_url": MIXED_URL},
                *({"id": site_id, **site} for site_id, site in UNPUBLISHED.items())]},
            **{f"/sites/{site_id}": site for site_id, site in UNPUBLISHED.items()},
        }
        body = replies.get(self.route())
        self.reply(200 if body else 404, body or {"type": "NOT_FOUND"})

    def do_PUT(self):
        sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        writes.append(sent)
        if sent.get("data", {}).get("headline") == "too long":
            self.reply(422, {"type": "SITE_SECTION_INVALID_DATA", "message": f"{MARK} echo",
                             "fields": [{"field": "headline", "message": f"{MARK} echo"}]})
        else:
            self.reply(200, {"name": "hero", "disabled": False, "data": SECTION})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.route() == "/uploads":
            # The file name sent is a plain ASCII one: Windows curl can't open other names.
            writes.append({"upload": b'filename="upload.png"' in raw and b"image/png" in raw})
            self.reply(201, {"id": "u1", "asset": {"url": CDN_URL}})
        elif self.route() == "/sites/g1/domain":
            writes.append(json.loads(raw))
            self.reply(201, {"name": "www.example.com", "status": "pending"})
        else:
            writes.append("verify")
            self.reply(200, {"name": "www.example.com", "status": "active"})

    def do_DELETE(self):
        writes.append(f"DELETE {self.route()}")
        self.send_response(204)
        self.end_headers()


def run(script, args, cwd):
    env = dict(os.environ, BRILA_API_KEY="test_key", CLAUDE_PROJECT_DIR=cwd)
    env.pop("BRILA_API_KEY_FILE", None)
    env.pop("BRILA_API_BASE", None)
    return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True,
                          encoding="utf-8", timeout=60, env=env, cwd=cwd)


def last_event(res):
    lines = res.stdout.strip().splitlines()
    return json.loads(lines[-1]) if lines else {}


server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_address[1]}"

with tempfile.TemporaryDirectory() as tmp:
    def edit(*args):
        writes.clear()
        res = run(EDIT, ["g1", *args, "--base", BASE], tmp)
        check(f"edit {' '.join(args)}: no site text on stdout or stderr",
              MARK not in res.stdout + res.stderr, res.stdout + res.stderr)
        return res

    res = run(EDIT, ["--sites", "--base", BASE], tmp)
    rows = last_event(res).get("sites")
    check("edit: lists sites by id and URL, without names",
          rows[:2] == [{"id": "g1", "url": "https://mock.brila.ai"}, {"id": "u1", "url": MIXED_URL}]
          and MARK not in res.stdout + res.stderr, res.stdout + res.stderr)
    check("edit: lists a site without a URL with a shell-safe name",
          rows[2:] == [{"id": "d1", "url": None, "name": DRAFT_SHOWN},
                       {"id": "d2", "url": None, "name": None}], str(rows))
    res = edit("--list")
    check("edit: lists the section names", last_event(res).get("sections") == ["hero", "advantages"],
          res.stdout + res.stderr)
    fields = last_event(edit("hero", "--fields")).get("fields", {})
    check("edit: reports field names, limits and item counts",
          fields.get("headline") == {"type": "string", "maxLength": 60}
          and fields.get("items") == {"type": "array", "maxItems": 6, "count": 2}, str(fields))
    res = run(EDIT, ["g1", "hero", "--show", "headline", "--base", BASE], tmp)
    check("edit: --show prints the one text field asked for",
          last_event(res) == {"event": "value", "section": "hero", "field": "headline",
                              "value": f"{MARK} old headline"}, res.stdout + res.stderr)
    res = edit("hero", "--show", "items")
    check("edit: --show refuses a list", last_event(res).get("error") == "NOT_TEXT", res.stdout)

    res = run(EDIT, ["g1", "advantages", "--copy", "--base", BASE], tmp)
    check("edit: --copy prints the site's own copy by path",
          last_event(res).get("text") == {"title": "Why people come back",
                                          "items.0.title": "Fast service",
                                          "items.0.description": "Ready in minutes",
                                          "items.1.name": "Tacos"}, res.stdout + res.stderr)
    check("edit: --copy leaves out customer text and unknown fields",
          CUSTOMER not in res.stdout + res.stderr, res.stdout + res.stderr)
    for path in ("items.0.quote.text", "items.1.review", "items.1.somethingNew", "_meta.template"):
        res = run(EDIT, ["g1", "advantages", "--show", path, "--base", BASE], tmp)
        check(f"edit: --show {path} is refused",
              last_event(res).get("error") == "NOT_TEXT" and CUSTOMER not in res.stdout + res.stderr,
              res.stdout + res.stderr)
    res = run(EDIT, ["g1", "advantages", "--show", "items.0.title", "--base", BASE], tmp)
    check("edit: --show prints a list item's title",
          last_event(res).get("value") == "Fast service", res.stdout + res.stderr)
    res = edit("hero", "--set", "headline=New = headline")
    check("edit: changes one field and sends the others unchanged",
          writes == [{"data": {**FULL, "headline": "New = headline"}}]
          and last_event(res).get("updated") == ["headline"], f"{writes} {res.stdout}")
    edit("hero", "--set", "items.1.title=Changed")
    check("edit: changes one list item and keeps the others",
          writes == [{"data": {**FULL,
                               "items": [{"title": f"{MARK} first"}, {"title": "Changed"}]}}],
          str(writes))
    edit("hero", "--disable")
    check("edit: hides a section without erasing it",
          writes == [{"data": FULL, "disabled": True}], str(writes))

    res = edit("hero", "--set", "headline=Кофейня «Ünal» & \"Co\"")
    check("edit: non-ASCII text and quotes arrive unchanged",
          writes == [{"data": {**FULL, "headline": "Кофейня «Ünal» & \"Co\""}}],
          f"{writes} {res.stdout}")

    picture = Path(tmp) / "my photos ü" / "фото 1; new.PNG"
    picture.parent.mkdir()
    picture.write_bytes(b"\x89PNG\r\n\x1a\n")
    res = edit("hero", "--image", f"image={picture}")
    check("image: uploads the file and sets its URL",
          writes == [{"upload": True}, {"data": {**FULL, "image": CDN_URL}}]
          and last_event(res).get("updated") == ["image"], f"{writes} {res.stdout}")
    res = edit("hero", "--image", f"image={tmp}/missing.png")
    check("image: a missing file is refused before any write",
          res.returncode == 2 and not writes, f"{writes} {res.stdout}")

    res = edit("--delete", "--confirm", "https://other.brila.ai")
    check("delete: a wrong URL deletes nothing",
          last_event(res).get("error") == "CONFIRM_MISMATCH" and not writes, f"{writes} {res.stdout}")
    res = edit("--delete")
    check("delete: no --confirm deletes nothing",
          res.returncode == 2 and not writes, f"{writes} {res.stdout}")
    res = edit("--delete", "--confirm", "https://mock.brila.ai/")
    check("delete: the site's own URL deletes it",
          writes == ["DELETE /sites/g1"] and last_event(res).get("event") == "deleted",
          f"{writes} {res.stdout}")
    res = edit("--delete", "--confirm", "Mock")
    check("delete: the name does not replace the URL of a live site",
          last_event(res).get("error") == "CONFIRM_MISMATCH" and not writes
          and "name" not in last_event(res), f"{writes} {res.stdout}")

    def delete(site_id, *confirm):
        writes.clear()
        return run(EDIT, [site_id, "--delete", *confirm, "--base", BASE], tmp)

    for wrong in ([], ["--confirm", ""], ["--confirm", "  "], ["--confirm", "Joe's"],
                  ["--confirm", "d1"], ["--confirm", "https://mock.brila.ai"]):
        res = delete("d1", *wrong)
        check(f"delete draft: {wrong[1:] or 'no --confirm'} deletes nothing",
              last_event(res).get("error") == "CONFIRM_MISMATCH" and not writes,
              f"{writes} {res.stdout}")
    check("delete draft: the refusal shows the shell-safe name",
          last_event(res).get("name") == DRAFT_SHOWN, res.stdout)
    for right in (DRAFT_SHOWN, DRAFT_NAME, "  joe's best  (ID)   café "):
        res = delete("d1", "--confirm", right)
        check(f"delete draft: the name {right!r} deletes it",
              writes == ["DELETE /sites/d1"]
              and last_event(res) == {"event": "deleted", "url": None, "name": DRAFT_SHOWN},
              f"{writes} {res.stdout}")
    res = delete("d2", "--confirm", "d9")
    check("delete draft without a name: a wrong value deletes nothing",
          last_event(res).get("error") == "CONFIRM_MISMATCH" and not writes, f"{writes} {res.stdout}")
    res = delete("d2", "--confirm", "d2")
    check("delete draft without a name: its id deletes it",
          writes == ["DELETE /sites/d2"], f"{writes} {res.stdout}")

    res = edit("--domain", "www.example.com")
    check("domain: attaches it",
          writes == [{"domain": "www.example.com"}]
          and last_event(res).get("status") == "pending", f"{writes} {res.stdout}")
    res = edit("--domain-verify")
    check("domain: verifies it",
          writes == ["verify"] and last_event(res).get("status") == "active", res.stdout)
    res = edit("--domain-remove")
    check("domain: removes it", writes == ["DELETE /sites/g1/domain"], f"{writes} {res.stdout}")
    res = edit("--domain", "not a domain")
    check("domain: a bad name is refused",
          res.returncode == 2 and not writes, f"{writes} {res.stdout}")
    res = edit("hero", "--set", "headline=too long")
    check("edit: an API error names the type and field only",
          last_event(res).get("type") == "SITE_SECTION_INVALID_DATA"
          and last_event(res).get("fields") == ["headline"] and res.returncode != 0, res.stdout)
    res = edit("hero", "--set", "items.9.title=x")
    check("edit: a missing list item is refused without a write",
          res.returncode == 2 and not writes, f"{writes} {res.stdout}")
    res = run(EDIT, ["g1", "--list", "--base", "https://evil.example"], tmp)
    check("edit: a foreign API base is refused",
          last_event(res).get("error") == "BASE_NOT_ALLOWED", res.stdout)
    res = run(EDIT, ["g1", "../../user/info", "--fields", "--base", BASE], tmp)
    check("edit: a traversing section name is refused",
          last_event(res).get("error") == "BAD_ID", res.stdout)

server.shutdown()
print()
print(f"{len(failures)} failure(s)" if failures else "ALL CHECKS PASSED")
sys.exit(1 if failures else 0)
