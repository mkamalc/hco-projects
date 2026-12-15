#!/usr/bin/env python3
"""Push the generated wiki/ pages to the ERP's Frappe Wiki (Wiki Document doctype).

Dry run by default: prints what it would create or update.

    python3 tools/build.py
    FRAPPE_URL=https://hortigroup.pk FRAPPE_API_KEY=... FRAPPE_API_SECRET=... \
        python3 tools/push_wiki.py --apply

Layout on the wiki (Reports space):
    projects                      group "Projects"
    projects/portfolio-summary    wiki/index.md
    projects/<slug>               wiki/projects/<slug>.md
    projects/design-projects/...           same layout for projects with wiki_section: design
    projects/<prog>               group for a programme (several agreements on one site)
    projects/<prog>/overview      wiki/programmes/<prog>.md
    projects/<prog>/<slug>        wiki/projects/<slug>.md for projects with programme_slug

Existing pages (matched by route) are updated in place and keep their published
state; new pages are created unpublished. Publishing is done by a person in the ERP.
A page last edited on the wiki by someone other than the API user (e.g. an approved
staff change request) is skipped and listed; add --force once its change is in the data.
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCTYPE = "Wiki Document"
# wiki_section (project.yaml) -> wiki group route and the summary file for it
SECTIONS = {
    "projects": {"route": "projects", "index": "index.md"},
    "design": {"route": "projects/design-projects", "index": "design-index.md"},
}


def api(method, path, body=None):
    url = os.environ["FRAPPE_URL"].rstrip("/") + path
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None)
    req.add_header("Authorization", f"token {os.environ['FRAPPE_API_KEY']}:{os.environ['FRAPPE_API_SECRET']}")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req) as r:
        return json.load(r)


def find(route, with_editor=False):
    fields = ["name", "modified_by"] if with_editor else ["name"]
    q = urllib.parse.urlencode({"filters": json.dumps([["route", "=", route]]), "fields": json.dumps(fields)})
    rows = api("GET", f"/api/resource/{urllib.parse.quote(DOCTYPE)}?{q}")["data"]
    if with_editor:
        return (rows[0]["name"], rows[0]["modified_by"]) if rows else (None, None)
    return rows[0]["name"] if rows else None


def pages():
    """(section, path under the section group, title, content, sort order, programme group or None)"""
    portfolio = {p["slug"]: p for p in json.loads((ROOT / "wiki/_data/portfolio.json").read_text())}
    for key, sec in SECTIONS.items():
        yield key, "portfolio-summary", "Portfolio Summary", (ROOT / "wiki" / sec["index"]).read_text(), 0, None
    for f in sorted((ROOT / "wiki/programmes").glob("*.md")):
        text = f.read_text()
        yield "projects", f"{f.stem}/overview", "Overview", text, 0, (f.stem, text.splitlines()[0].lstrip("# ").strip())
    for i, f in enumerate(sorted((ROOT / "wiki/projects").glob("*.md")), start=1):
        text = f.read_text()
        meta = portfolio.get(f.stem, {})
        title = meta.get("title") or meta.get("name") or text.splitlines()[0].lstrip("# ").strip()
        ps = meta.get("programme_slug")
        prog = (ps, meta.get("programme")) if ps else None
        yield meta.get("wiki_section", "projects"), (f"{ps}/{f.stem}" if ps else f.stem), title, text, i, prog


def main():
    apply = "--apply" in sys.argv
    force = "--force" in sys.argv
    me = api("GET", "/api/method/frappe.auth.get_logged_user")["message"] if apply else None
    skipped = []
    base = f"/api/resource/{urllib.parse.quote(DOCTYPE)}"
    groups = {}
    prog_groups = {}
    for section, path, title, content, order, prog in pages():
        GROUP_ROUTE = SECTIONS[section]["route"]
        route = f"{GROUP_ROUTE}/{path}"
        slug = path.split("/")[-1]
        if not apply:
            print(f"[dry run] {route}  ({title}, {len(content)} chars)")
            continue
        if section not in groups:
            groups[section] = find(GROUP_ROUTE)
            if not groups[section]:
                sys.exit(f"Group {GROUP_ROUTE} not found on the wiki; create it first.")
        group = parent = groups[section]
        if prog:                       # nest the page under its programme group, creating it if needed
            pslug, pname = prog
            if pslug not in prog_groups:
                proute = f"{GROUP_ROUTE}/{pslug}"
                prog_groups[pslug] = find(proute) or api("POST", base, {
                    "title": pname, "slug": pslug, "route": proute, "parent_wiki_document": group,
                    "is_group": 1, "is_published": 0})["data"]["name"]
            parent = prog_groups[pslug]
        name, editor = find(route, with_editor=True)
        if name and editor != me and not force:
            # someone else changed this page on the wiki (e.g. an approved staff edit): do not overwrite it
            skipped.append(f"{route} (last edited by {editor})")
            continue
        if name:
            api("PUT", f"{base}/{name}", {"content": content, "title": title})   # title carries the red marker
            print(f"updated {route}")
        else:
            api("POST", base, {"title": title, "slug": slug, "route": route, "content": content,
                               "parent_wiki_document": parent, "is_group": 0, "is_published": 0,
                               "sort_order": order})
            print(f"created {route} (unpublished)")
    if skipped:
        print("NOT updated - edited on the wiki by someone else. Copy their change into the data files, "
              "then re-run with --force:\n  " + "\n  ".join(skipped))
    if not apply:
        print("Nothing sent. Add --apply (with FRAPPE_URL / FRAPPE_API_KEY / FRAPPE_API_SECRET set) to push.")


if __name__ == "__main__":
    main()
