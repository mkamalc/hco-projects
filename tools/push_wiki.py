#!/usr/bin/env python3
"""Push the generated wiki/ pages to the Frappe Wiki on the ERP (Wiki Page doctype).

Dry run by default: prints what it would create or update.

    python3 tools/build.py
    FRAPPE_URL=https://hortigroup.pk FRAPPE_API_KEY=... FRAPPE_API_SECRET=... \
        python3 tools/push_wiki.py --apply

Routes:  wiki/index.md             -> <prefix>
         wiki/projects/<slug>.md   -> <prefix>/<slug>
Pages are created unpublished; publish and add them to a Wiki Space sidebar in the ERP.
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PREFIX = os.environ.get("WIKI_ROUTE_PREFIX", "projects")


def api(method, path, body=None):
    url = os.environ["FRAPPE_URL"].rstrip("/") + path
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None)
    req.add_header("Authorization", f"token {os.environ['FRAPPE_API_KEY']}:{os.environ['FRAPPE_API_SECRET']}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req) as r:
        return json.load(r)


def pages():
    yield PREFIX, "Projects", (ROOT / "wiki/index.md").read_text()
    for f in sorted((ROOT / "wiki/projects").glob("*.md")):
        text = f.read_text()
        title = text.splitlines()[0].lstrip("# ").strip()
        yield f"{PREFIX}/{f.stem}", title, text


def main():
    apply = "--apply" in sys.argv
    for route, title, content in pages():
        if not apply:
            print(f"[dry run] {route}  ({title}, {len(content)} chars)")
            continue
        q = urllib.parse.urlencode({"filters": json.dumps([["route", "=", route]]), "fields": json.dumps(["name"])})
        found = api("GET", f"/api/resource/Wiki Page?{q}".replace(" ", "%20"))["data"]
        doc = {"title": title, "route": route, "content": content}
        if found:
            api("PUT", f"/api/resource/Wiki%20Page/{found[0]['name']}", doc)
            print(f"updated {route}")
        else:
            api("POST", "/api/resource/Wiki%20Page", dict(doc, published=0))
            print(f"created {route}")
    if not apply:
        print("Nothing sent. Add --apply (with FRAPPE_URL / FRAPPE_API_KEY / FRAPPE_API_SECRET set) to push.")


if __name__ == "__main__":
    main()
