#!/usr/bin/env python3
"""Push the generated wiki/ pages to the ERP's Frappe Wiki (Wiki Document doctype).

Dry run by default: prints what it would create or update.

    python3 tools/build.py
    FRAPPE_URL=https://hortigroup.pk FRAPPE_API_KEY=... FRAPPE_API_SECRET=... \
        python3 tools/push_wiki.py --apply

Layout on the wiki (Reports space):
    reports/projects                      group "Projects"
    reports/projects/portfolio-summary    wiki/index.md
    reports/projects/<slug>               wiki/projects/<slug>.md

Existing pages (matched by route) are updated in place and keep their published
state; new pages are created unpublished. Publishing is done by a person in the ERP.
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCTYPE = "Wiki Document"
GROUP_ROUTE = os.environ.get("WIKI_GROUP_ROUTE", "reports/projects")


def api(method, path, body=None):
    url = os.environ["FRAPPE_URL"].rstrip("/") + path
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None)
    req.add_header("Authorization", f"token {os.environ['FRAPPE_API_KEY']}:{os.environ['FRAPPE_API_SECRET']}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req) as r:
        return json.load(r)


def find(route):
    q = urllib.parse.urlencode({"filters": json.dumps([["route", "=", route]]), "fields": json.dumps(["name"])})
    rows = api("GET", f"/api/resource/{urllib.parse.quote(DOCTYPE)}?{q}")["data"]
    return rows[0]["name"] if rows else None


def pages():
    yield "portfolio-summary", "Portfolio Summary", (ROOT / "wiki/index.md").read_text(), 0
    for i, f in enumerate(sorted((ROOT / "wiki/projects").glob("*.md")), start=1):
        text = f.read_text()
        title = text.splitlines()[0].lstrip("# ").strip()
        yield f.stem, title, text, i


def main():
    apply = "--apply" in sys.argv
    base = f"/api/resource/{urllib.parse.quote(DOCTYPE)}"
    group = find(GROUP_ROUTE) if apply else None
    if apply and not group:
        sys.exit(f"Group {GROUP_ROUTE} not found on the wiki; create it first.")
    for slug, title, content, order in pages():
        route = f"{GROUP_ROUTE}/{slug}"
        if not apply:
            print(f"[dry run] {route}  ({title}, {len(content)} chars)")
            continue
        name = find(route)
        if name:
            api("PUT", f"{base}/{name}", {"content": content})
            print(f"updated {route}")
        else:
            api("POST", base, {"title": title, "slug": slug, "route": route, "content": content,
                               "parent_wiki_document": group, "is_group": 0, "is_published": 0,
                               "sort_order": order})
            print(f"created {route} (unpublished)")
    if not apply:
        print("Nothing sent. Add --apply (with FRAPPE_URL / FRAPPE_API_KEY / FRAPPE_API_SECRET set) to push.")


if __name__ == "__main__":
    main()
