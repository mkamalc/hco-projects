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
    reports/projects/<prog>               group for a programme (several agreements on one site)
    reports/projects/<prog>/overview      wiki/programmes/<prog>.md
    reports/projects/<prog>/<slug>        wiki/projects/<slug>.md for projects with programme_slug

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
    """(path under the Projects group, title, content, sort order, programme group or None)"""
    portfolio = {p["slug"]: p for p in json.loads((ROOT / "wiki/_data/portfolio.json").read_text())}
    yield "portfolio-summary", "Portfolio Summary", (ROOT / "wiki/index.md").read_text(), 0, None
    for f in sorted((ROOT / "wiki/programmes").glob("*.md")):
        text = f.read_text()
        yield f"{f.stem}/overview", "Overview", text, 0, (f.stem, text.splitlines()[0].lstrip("# ").strip())
    for i, f in enumerate(sorted((ROOT / "wiki/projects").glob("*.md")), start=1):
        text = f.read_text()
        meta = portfolio.get(f.stem, {})
        title = meta.get("name") or text.splitlines()[0].lstrip("# ").strip()
        ps = meta.get("programme_slug")
        prog = (ps, meta.get("programme")) if ps else None
        yield (f"{ps}/{f.stem}" if ps else f.stem), title, text, i, prog


def main():
    apply = "--apply" in sys.argv
    base = f"/api/resource/{urllib.parse.quote(DOCTYPE)}"
    group = find(GROUP_ROUTE) if apply else None
    if apply and not group:
        sys.exit(f"Group {GROUP_ROUTE} not found on the wiki; create it first.")
    prog_groups = {}
    for path, title, content, order, prog in pages():
        route = f"{GROUP_ROUTE}/{path}"
        slug = path.split("/")[-1]
        if not apply:
            print(f"[dry run] {route}  ({title}, {len(content)} chars)")
            continue
        parent = group
        if prog:                       # nest the page under its programme group, creating it if needed
            pslug, pname = prog
            if pslug not in prog_groups:
                proute = f"{GROUP_ROUTE}/{pslug}"
                prog_groups[pslug] = find(proute) or api("POST", base, {
                    "title": pname, "slug": pslug, "route": proute, "parent_wiki_document": group,
                    "is_group": 1, "is_published": 0})["data"]["name"]
            parent = prog_groups[pslug]
        name = find(route)
        if name:
            api("PUT", f"{base}/{name}", {"content": content})
            print(f"updated {route}")
        else:
            api("POST", base, {"title": title, "slug": slug, "route": route, "content": content,
                               "parent_wiki_document": parent, "is_group": 0, "is_published": 0,
                               "sort_order": order})
            print(f"created {route} (unpublished)")
    if not apply:
        print("Nothing sent. Add --apply (with FRAPPE_URL / FRAPPE_API_KEY / FRAPPE_API_SECRET set) to push.")


if __name__ == "__main__":
    main()
