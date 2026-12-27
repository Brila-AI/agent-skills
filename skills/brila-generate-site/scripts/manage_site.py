#!/usr/bin/env python3
"""Change a Brila site: sections, images, custom domain, removal.

The script reads a section, changes the fields named on the command line, and writes the section
back. The API replaces a section with what it receives, so the script always sends every field.
Stdout carries one JSON line with section names, field names, limits and counts. --copy and --show
also print the site's own copy (titles, headlines, descriptions). Customer quotes, review text and
reviewer names are never printed. A business name is printed only for a site that has no live URL,
because --delete then takes the name as its confirmation.

    manage_site.py --sites
    manage_site.py <site_id> --list
    manage_site.py <site_id> <section> --fields | --copy | --show items.1.title
    manage_site.py <site_id> <section> --set headline="New headline"
    manage_site.py <site_id> <section> --image image=/path/photo.jpg
    manage_site.py <site_id> <section> --disable | --enable
    manage_site.py <site_id> --domain www.example.com | --domain-verify | --domain-remove
    manage_site.py <site_id> --delete --confirm https://the-site.brila.ai
    manage_site.py <site_id> --delete --confirm "Business name"    (a site with no live URL)

The API key and the API base are handled exactly as in brila_generate.py. On Windows call the
interpreter `py -3`.
"""

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import unicodedata

from brila_generate import (ALLOW_CUSTOM_BASE_ENV, InputRefused, api_request, emit, resolve_api_key,
                            resolve_base, safe_json)

FIELD_TYPES = frozenset({"string", "number", "integer", "boolean", "array", "object"})
FIELD_LIMITS = ("minLength", "maxLength", "minItems", "maxItems")
# The only text the script prints. An allow-list, so a new customer-written field stays hidden.
COPY_KEYS = frozenset({"title", "subtitle", "headline", "description", "name", "label",
                       "imageTitle"})
CUSTOMER_KEYS = frozenset({"quote", "review"})
# The API refuses these two in an update: it keeps its own copy of them.
SERVER_KEYS = frozenset({"$schema", "_meta"})
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".webp": "image/webp", ".svg": "image/svg+xml"}
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_NAME = re.compile(r"[A-Za-z0-9_]{1,64}\Z")
_ERROR_NAME = re.compile(r"[A-Za-z0-9_.-]{1,80}\Z")
_URL = re.compile(r"https://[A-Za-z0-9.-]{1,120}(/[A-Za-z0-9._~/-]{0,200})?\Z")
_DOMAIN = re.compile(r"(?=.{1,253}\Z)(?:[a-z0-9-]{1,63}\.)+[a-z0-9-]{2,63}\Z")
# Besides letters, marks and digits, what a printed business name may hold. The name comes from a
# listing and ends up in a shell argument, so quotes, `$`, backticks and backslashes are dropped.
NAME_PUNCTUATION = frozenset(" .,&'\u2019()-")


class Refused(ValueError):
    """A value the script will not act on. `code` is the error name it reports."""

    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.details = details


class ApiFailed(Exception):
    """A call the API rejected. Carries names only: a message can quote site content."""

    def __init__(self, status, body):
        super().__init__(str(status))
        self.line = {"error": "REQUEST_FAILED", "http_status": status}
        if _ERROR_NAME.match(str(body.get("type") or "")):
            self.line["type"] = body["type"]
        fields = [str(f.get("field") or "") for f in body.get("fields") or [] if isinstance(f, dict)]
        if fields:
            self.line["fields"] = [name for name in fields if _ERROR_NAME.match(name)]


class Api:
    """The public API of one account."""

    def __init__(self, root, api_key):
        self.root = root
        self.api_key = api_key

    def call(self, method, path, body=None, upload=None):
        status, payload = api_request(method, self.root + path, self.api_key, body, upload)
        if status is None:
            raise Refused("REQUEST_FAILED", "the request did not reach the API")
        parsed = safe_json(payload)
        parsed = parsed if isinstance(parsed, dict) else {}
        if status >= 300:
            raise ApiFailed(status, parsed)
        return parsed


def describe_field(spec, value):
    """Type and limits of one field, from the section schema. No text from the site."""
    info = {}
    if spec.get("type") in FIELD_TYPES:
        info["type"] = spec["type"]
    info.update({k: spec[k] for k in FIELD_LIMITS if isinstance(spec.get(k), int)})
    if spec.get("readOnly") is True:
        info["readOnly"] = True
    if isinstance(value, list):
        info["count"] = len(value)
    item_fields = (spec.get("items") or {}).get("properties") or {}
    if item_fields:
        info["item_fields"] = [name for name in item_fields if _NAME.match(name)]
    return info


def describe(data):
    properties = (data.get("$schema") or {}).get("properties") or {}
    return {name: describe_field(spec, data.get(name))
            for name, spec in properties.items() if _NAME.match(name) and isinstance(spec, dict)}


def site_copy(node, prefix=""):
    """Map each path to the site's own text. Descends into `items` lists only."""
    found = {}
    for key, value in node.items():
        if key in COPY_KEYS and isinstance(value, str):
            found[prefix + key] = value
        elif key == "items" and isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, dict):
                    found.update(site_copy(item, f"{prefix}items.{index}."))
    return found


def customer_entries(data):
    """How many list items carry customer text that --copy leaves out."""
    items = data.get("items") if isinstance(data.get("items"), list) else []
    return sum(1 for item in items if isinstance(item, dict) and CUSTOMER_KEYS & item.keys())


def show_copy(section, data):
    return {"event": "copy", "section": section, "text": site_copy(data),
            "customer_quotes_hidden": customer_entries(data)}


def show_field(section, path, data):
    """One field the user asked about, from the site's own copy only."""
    value = site_copy(data).get(path)
    if value is None:
        raise Refused("NOT_TEXT", "--show prints a title, headline or description; see --copy")
    return {"event": "value", "section": section, "field": path, "value": value}


def parse_edit(raw, is_json=False):
    path, separator, value = raw.partition("=")
    parts = path.split(".")
    if not separator or not all(_NAME.match(p) for p in parts) or parts[0] == "_meta":
        raise Refused("BAD_FIELD", "use field=value or list.0.field=value")
    return path, parts, json.loads(value) if is_json else value


def image_file(path):
    """Return (extension, content type), or refuse: only a real image file is uploaded."""
    extension = os.path.splitext(path)[1].lower()
    if extension not in IMAGE_TYPES or not os.path.isfile(path):
        raise Refused("BAD_IMAGE", "--image needs an existing png, jpeg, webp or svg file")
    return extension, IMAGE_TYPES[extension]


def upload_image(api, path):
    """Upload one image under a plain ASCII name and return its CDN URL."""
    extension, content_type = image_file(path)
    with tempfile.TemporaryDirectory() as directory:
        shutil.copyfile(path, os.path.join(directory, f"upload{extension}"))
        upload = (directory, f"upload{extension}", content_type)
        body = api.call("POST", "/uploads", upload=upload)
    url = str((body.get("asset") or {}).get("url") or "")
    if not url:
        raise Refused("UPLOAD_FAILED", "the upload did not return an image URL")
    return url


def child_key(node, part):
    if isinstance(node, list) and part.isdigit() and int(part) < len(node):
        return int(part)
    if isinstance(node, dict):
        return part
    raise Refused("BAD_FIELD", f"no such list item or field: {part}")


def edited_data(current, edits):
    """Every field of the section, with the edits applied."""
    data = json.loads(json.dumps({k: v for k, v in current.items() if k not in SERVER_KEYS}))
    for _path, parts, value in edits:
        node = data
        for part in parts[:-1]:
            key = child_key(node, part)
            node = node[key] if isinstance(node, list) else node.get(key)
        node[child_key(node, parts[-1])] = value
    return data


def safe_name(value):
    """A business name that is harmless on a command line, or an empty string."""
    text = unicodedata.normalize("NFC", str(value or ""))
    kept = "".join(c for c in text
                   if c in NAME_PUNCTUATION or unicodedata.category(c)[0] in "LMN")
    return " ".join(kept.split())[:200]


def printable_url(site):
    url = str(site.get("site_url") or "")
    return url if _URL.match(url) else None


def site_row(site):
    """Id, live URL and domain. A site without a URL also gets its name, to tell it apart."""
    row = {"id": site["id"], "url": printable_url(site)}
    if row["url"] is None:
        row["name"] = safe_name(site.get("name")) or None
    if site.get("domain"):
        row["domain"] = domain_row(site["domain"])
    return row


def list_sites(api, page):
    body = api.call("GET", f"/sites?per_page=100&page={page}")
    rows = [site_row(site) for site in body.get("sites") or []
            if _ID.match(str(site.get("id") or ""))]
    return {"event": "sites", "total": int(body.get("total") or len(rows)), "sites": rows}


def domain_row(body):
    name, status = str(body.get("name") or ""), str(body.get("status") or "")
    return {"name": name if _DOMAIN.match(name) else None,
            "status": status if _NAME.match(status) else None}


def change_domain(api, args):
    path = f"/sites/{args.site_id}/domain"
    if args.domain:
        name = args.domain.strip().lower()
        if not _DOMAIN.match(name):
            raise Refused("BAD_DOMAIN", "give a bare domain name, such as www.example.com")
        return {"event": "domain", **domain_row(api.call("POST", path, {"domain": name}))}
    if args.domain_verify:
        return {"event": "domain", **domain_row(api.call("POST", f"{path}/verify"))}
    api.call("DELETE", path)
    return {"event": "domain_removed"}


def confirms(confirm, site_id, site):
    """True when `confirm` repeats the live URL. A site without one is confirmed by its name, and a
    site that also has no usable name by its id."""
    wanted = (confirm or "").strip()
    url = str(site.get("site_url") or "")
    if url and wanted.rstrip("/").lower() == url.rstrip("/").lower():
        return True
    if printable_url(site):
        return False
    name = safe_name(site.get("name")).casefold()
    return safe_name(wanted).casefold() == name if name else wanted == site_id


def delete_site(api, args):
    """Delete only when --confirm names this site: see confirms()."""
    site = api.call("GET", f"/sites/{args.site_id}")
    url = printable_url(site)
    named = {} if url else {"name": safe_name(site.get("name")) or None}
    if not confirms(args.confirm, args.site_id, site):
        raise Refused("CONFIRM_MISMATCH",
                      "--delete needs --confirm with the live URL of this site, or with its name "
                      "if it has no URL (see --sites)", **named)
    api.call("DELETE", f"/sites/{args.site_id}")
    return {"event": "deleted", "url": url, **named}


def read_line(args, data):
    """The line for a command that only reads, or None for an edit."""
    if args.fields:
        return {"event": "fields", "section": args.section, "fields": describe(data)}
    if args.copy:
        return show_copy(args.section, data)
    if args.show:
        return show_field(args.section, args.show, data)
    return None


def upload_images(api, images):
    """Turn --image PATH=FILE into edits. Every file is checked before the first upload."""
    wanted = [parse_edit(raw) for raw in images]
    for _path, _parts, file_name in wanted:
        image_file(file_name)
    return [(path, parts, upload_image(api, file_name)) for path, parts, file_name in wanted]


def change_section(api, args, edits):
    path = f"/sites/{args.site_id}/sections/{args.section}"
    section = api.call("GET", path)
    data = section.get("data") or {}
    line = read_line(args, data)
    if line:
        return line
    edits = edits + upload_images(api, args.image)
    update = {"data": edited_data(data, edits)}
    if args.enable or args.disable:
        update["disabled"] = args.disable
    api.call("PUT", path, update)
    done = {"event": "done", "section": args.section, "updated": [p for p, _, _ in edits]}
    if "disabled" in update:
        done["disabled"] = update["disabled"]
    return done


def parse_args():
    parser = argparse.ArgumentParser(description="Change a Brila site.", allow_abbrev=False)
    parser.add_argument("site_id", nargs="?")
    parser.add_argument("section", nargs="?")
    parser.add_argument("--sites", action="store_true", help="print your site ids and live URLs")
    parser.add_argument("--page", type=int, default=1, help="page of --sites, 100 per page")
    parser.add_argument("--list", action="store_true", help="print the section names")
    parser.add_argument("--fields", action="store_true", help="print field names and limits")
    parser.add_argument("--copy", action="store_true", help="print the section's titles and copy")
    parser.add_argument("--show", metavar="PATH", help="print one title, headline or description")
    parser.add_argument("--set", action="append", default=[], metavar="PATH=TEXT")
    parser.add_argument("--set-json", action="append", default=[], metavar="PATH=JSON")
    parser.add_argument("--image", action="append", default=[], metavar="PATH=FILE")
    shown = parser.add_mutually_exclusive_group()
    shown.add_argument("--enable", action="store_true", help="show the section")
    shown.add_argument("--disable", action="store_true", help="hide the section")
    parser.add_argument("--domain", metavar="NAME", help="attach a custom domain")
    parser.add_argument("--domain-verify", action="store_true", help="check the domain now")
    parser.add_argument("--domain-remove", action="store_true", help="detach the domain")
    parser.add_argument("--delete", action="store_true", help="remove the site; needs --confirm")
    parser.add_argument("--confirm", metavar="URL_OR_NAME",
                        help="the live URL of the site to remove, or its name if it has no URL")
    parser.add_argument("--api-key-file", default=os.environ.get("BRILA_API_KEY_FILE"))
    parser.add_argument("--base", default=os.environ.get("BRILA_API_BASE", "https://api.brila.ai"))
    return parser.parse_args()


def connect(args):
    try:
        root = resolve_base(args.base, allow_custom=os.environ.get(ALLOW_CUSTOM_BASE_ENV) == "1")
    except InputRefused as e:
        raise Refused("BASE_NOT_ALLOWED", str(e)) from e
    api_key = resolve_api_key(args.api_key_file)
    if not api_key:
        raise Refused("MISSING_CREDENTIALS", "set BRILA_API_KEY or use --api-key-file")
    if shutil.which("curl") is None:
        raise Refused("CURL_NOT_FOUND", "curl was not found on PATH")
    return Api(f"{root}/api/public/v1", api_key)


def check_ids(args):
    if not args.site_id:
        raise Refused("MISSING_INPUT", "name a site id, or use --sites to find it")
    if not _ID.match(args.site_id) or (args.section and not _ID.match(args.section)):
        raise Refused("BAD_ID", "ids and section names contain only letters, digits, '-' and '_'")


def run(args):
    if args.sites:
        return list_sites(connect(args), args.page)
    check_ids(args)
    edits = ([parse_edit(item) for item in args.set]
             + [parse_edit(item, is_json=True) for item in args.set_json])
    api = connect(args)
    if args.delete:
        return delete_site(api, args)
    if args.domain or args.domain_verify or args.domain_remove:
        return change_domain(api, args)
    if args.list:
        body = api.call("GET", f"/sites/{args.site_id}/sections")
        names = [n for n in body.get("sections") or [] if _ID.match(str(n))]
        return {"event": "sections", "sections": names}
    acts = (args.fields or args.copy or args.show or edits or args.image or args.enable
            or args.disable)
    if not args.section or not acts:
        raise Refused("MISSING_INPUT",
                      "name a section and --fields, --copy, --show, --set, --image or --disable")
    return change_section(api, args, edits)


def main():
    args = parse_args()
    try:
        line, code = run(args), 0
    except Refused as e:
        line, code = {"error": e.code, "message": str(e), **e.details}, 2
    except ApiFailed as e:
        line, code = e.line, 1
    except (OSError, ValueError) as e:
        line, code = {"error": "FAILED", "message": type(e).__name__}, 1
    emit(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
