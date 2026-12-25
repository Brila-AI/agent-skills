#!/usr/bin/env python3
"""Build a self-contained reviews widget from a Brila site.

The script fetches the reviews and writes the HTML file itself, so review text never passes
through the agent. Stdout carries one JSON line with the file path and the number of reviews.

Credentials: the API key comes from $BRILA_API_KEY or --api-key-file and reaches curl over stdin,
never as a command-line argument. It goes only to brila.ai or loopback, unless the user sets
BRILA_ALLOW_CUSTOM_BASE=1. HTTP goes through `curl`, because Cloudflare resets Python's TLS
fingerprint on this API. On Windows call the interpreter `py -3`.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

API_DOMAIN = "brila.ai"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
THEME_DEFAULTS = {"accent": "#2b2b2b", "background": "#ffffff", "text": "#1a1a1a",
                  "font": "inherit", "radius": "12px"}
# No `;`, braces or angle brackets: a theme value cannot leave its CSS declaration.
_THEME_VALUE = re.compile(r"[A-Za-z0-9 #(),.%'\"_-]{1,120}\Z")
_SITE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_HOSTNAME = re.compile(r"[a-z0-9.-]+\Z")

WIDGET_CSS = """
.brila-reviews { background: var(--brila-background); color: var(--brila-text);
  font-family: var(--brila-font); display: grid; gap: 16px; padding: 16px;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); }
.brila-reviews-card { border: 1px solid var(--brila-accent); border-radius: var(--brila-radius);
  margin: 0; padding: 20px; }
.brila-reviews-stars { color: var(--brila-accent); }
.brila-reviews-text { margin: 8px 0; }
.brila-reviews-author { font-size: .9em; opacity: .75; }
"""

WIDGET_JS = """
(function (root, reviews) {
  function add(parent, tag, name, text) {
    var node = document.createElement(tag);
    node.className = "brila-reviews-" + name;
    node.textContent = text;
    parent.appendChild(node);
    return node;
  }
  reviews.forEach(function (review) {
    var card = add(root, "figure", "card", "");
    if (review.rating) add(card, "div", "stars", "\\u2605".repeat(Math.round(review.rating)));
    add(card, "blockquote", "text", review.text);
    if (review.author) add(card, "figcaption", "author", review.author);
  });
})(document.currentScript.previousElementSibling, __REVIEWS__);
"""


class Refused(ValueError):
    """A value the script will not act on. `code` is the error name it reports."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def emit(obj):
    print(json.dumps(obj), flush=True)


def check_base(raw):
    """Return the API base without a trailing slash, or refuse it: the key is sent there."""
    parsed = urlsplit(raw.strip())
    host = (parsed.hostname or "").lower()
    loopback = host in LOOPBACK_HOSTS
    ours = host == API_DOMAIN or (host.endswith("." + API_DOMAIN) and _HOSTNAME.match(host))
    custom = os.environ.get("BRILA_ALLOW_CUSTOM_BASE") == "1"
    secure = parsed.scheme == "https" or (parsed.scheme == "http" and loopback)
    if parsed.username or parsed.password or not secure or not (loopback or ours or custom):
        raise Refused("BASE_NOT_ALLOWED",
                      f"the API key is sent only to {API_DOMAIN} over https, or loopback")
    return raw.strip().rstrip("/")


def check_out_path(path):
    resolved = os.path.abspath(os.path.expanduser(path))
    if (not resolved.lower().endswith((".html", ".htm")) or os.path.islink(resolved)
            or os.path.isdir(resolved) or not os.path.isdir(os.path.dirname(resolved))):
        raise Refused("BAD_OUTPUT_PATH",
                      f"the output must be an .html file in an existing directory: {resolved}")
    return resolved


def theme_css(args):
    values = {name: getattr(args, name) or default for name, default in THEME_DEFAULTS.items()}
    for name, value in values.items():
        if not _THEME_VALUE.match(value):
            raise Refused("BAD_STYLE", f"--{name} is not a plain CSS value")
    declarations = " ".join(f"--brila-{name}: {value};" for name, value in values.items())
    return f".brila-reviews {{ {declarations} }}"


def custom_css(path):
    """The caller's own rules. They may not close the <style> block or load anything."""
    if not path:
        return ""
    with open(os.path.expanduser(path), encoding="utf-8") as f:
        css = f.read()
    if "<" in css or "@import" in css.lower() or "url(" in css.lower():
        raise Refused("BAD_STYLE", "the CSS file must not contain '<', '@import' or 'url('")
    return css


def api_get(url, api_key):
    """GET a JSON object. The key goes to curl on stdin, so it never appears in argv."""
    escaped = api_key.replace("\\", "\\\\").replace('"', '\\"')
    cmd = ["curl", "-sS", "--max-time", "60", "--max-filesize", str(2 * 1024 * 1024), url,
           "-K", "-", "-H", "Accept: application/json", "-w", "\n%{http_code}"]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=90, encoding="utf-8",
                            errors="replace", input=f'header = "Api-Key: {escaped}"\n')
    if result.returncode != 0:
        raise Refused("REQUEST_FAILED", result.stderr.strip() or "curl failed")
    payload, _, status = result.stdout.rpartition("\n")
    try:
        body = json.loads(payload)
    except ValueError:
        body = None
    if status.strip() != "200" or not isinstance(body, dict):
        error = body.get("type") if isinstance(body, dict) else None
        raise Refused("REQUEST_FAILED", f"HTTP {status.strip()} {error or ''}".strip())
    return body


def collect_reviews(section):
    reviews = []
    for item in (section.get("data") or {}).get("items") or []:
        quote = item.get("quote") or {}
        if str(quote.get("text") or "").strip():
            rating = quote.get("rating")
            reviews.append({"text": str(quote["text"]), "author": str(quote.get("author") or ""),
                            "rating": rating if isinstance(rating, (int, float)) else None})
    return reviews


def embed_json(value):
    # `<` becomes \u003c, so a review containing </script> cannot close the block.
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c")


def review_markup(review):
    markup = {"@type": "Review", "reviewBody": review["text"]}
    if review["author"]:
        markup["author"] = {"@type": "Person", "name": review["author"]}
    if review["rating"]:
        markup["reviewRating"] = {"@type": "Rating", "ratingValue": review["rating"],
                                  "bestRating": 5}
    return markup


def json_ld(site, business_type, reviews):
    data = {"@context": "https://schema.org", "@type": business_type, "name": site.get("name"),
            "url": site.get("site_url"), "review": [review_markup(r) for r in reviews]}
    if site.get("rating") and site.get("reviews_count"):
        data["aggregateRating"] = {"@type": "AggregateRating", "ratingValue": site["rating"],
                                   "reviewCount": site["reviews_count"]}
    return f'<script type="application/ld+json">{embed_json(data)}</script>\n'


def render(css, reviews, structured_data):
    script = WIDGET_JS.replace("__REVIEWS__", embed_json(reviews))
    return (f"<style>{WIDGET_CSS}{css}</style>\n"
            f'<div class="brila-reviews"></div>\n<script>{script}</script>\n{structured_data}')


def parse_args():
    parser = argparse.ArgumentParser(description="Build a reviews widget from a Brila site.",
                                     allow_abbrev=False)
    parser.add_argument("site_id")
    parser.add_argument("--out", default=None, help="default: brila-reviews.html in the project")
    parser.add_argument("--css", default=None, help="file with your own .brila-reviews rules")
    for name, default in THEME_DEFAULTS.items():
        parser.add_argument(f"--{name}", default=None, help=f"default: {default}")
    parser.add_argument("--business-type", default="LocalBusiness", help="schema.org type")
    parser.add_argument("--no-jsonld", action="store_true",
                        help="use when the store is not the same business")
    parser.add_argument("--api-key-file", default=os.environ.get("BRILA_API_KEY_FILE"))
    parser.add_argument("--base", default=os.environ.get("BRILA_API_BASE", "https://api.brila.ai"))
    return parser.parse_args()


def resolve_api_key(key_file):
    if not key_file:
        return os.environ.get("BRILA_API_KEY")
    with open(os.path.expanduser(key_file), encoding="utf-8") as f:
        return f.read().strip()


def build(args):
    if not _SITE_ID.match(args.site_id):
        raise Refused("BAD_SITE_ID", "a site id contains only letters, digits, '-' and '_'")
    base = check_base(args.base) + "/api/public/v1"
    default_out = os.path.join(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd(),
                               "brila-reviews.html")
    out = check_out_path(args.out or default_out)
    css = theme_css(args) + custom_css(args.css)
    api_key = resolve_api_key(args.api_key_file)
    if not api_key:
        raise Refused("MISSING_CREDENTIALS", "set BRILA_API_KEY or use --api-key-file")
    if shutil.which("curl") is None:
        raise Refused("CURL_NOT_FOUND", "curl was not found on PATH")

    site = api_get(f"{base}/sites/{args.site_id}", api_key)
    reviews = collect_reviews(api_get(f"{base}/sites/{args.site_id}/sections/advantages", api_key))
    if not reviews:
        raise Refused("NO_REVIEWS", "this site has no quoted reviews to show")
    structured_data = "" if args.no_jsonld else json_ld(site, args.business_type, reviews)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(render(css, reviews, structured_data))
    return {"event": "done", "widget_path": out, "reviews": len(reviews),
            "jsonld": bool(structured_data)}


def main():
    args = parse_args()
    try:
        emit(build(args))
    except Refused as e:
        emit({"error": e.code, "message": str(e)})
        return 2
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        emit({"error": "FAILED", "message": str(e)})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
