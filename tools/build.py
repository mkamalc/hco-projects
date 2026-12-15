#!/usr/bin/env python3
"""Build the project database: validate every project, work out billed / pending,
and write wiki pages (markdown) plus a JSON roll-up.

    python3 tools/build.py            # validate + write wiki/ and wiki/_data/
    python3 tools/build.py --check    # validate only; exit 1 on errors

Layout read from projects/<slug>/:
    project.yaml        contract header, terms, payments received
    boq.csv             ref,section,item_no,description,unit,qty,rate,amount,notes[,revised_qty]
                        revised_qty (optional) = quantity after reductions / variations / extra work
    bills/<NO>.yaml     one per bill (stated figures from the payment certificate)
    bills/<NO>.csv      ref,qty_to_date[,damaged,remarks]   (cumulative, measured bills only)
"""
import csv
import json
import re
import sys
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PROJECTS = ROOT / "projects"
WIKI = ROOT / "wiki"


# ---------- helpers ----------

def num(v):
    if v in (None, ""):
        return None
    return float(str(v).replace(",", ""))


def rs(v, dp=0):
    if v is None:
        return "-"
    s = f"{abs(v):,.{dp}f}"
    return f"({s})" if v < 0 else s


def pct(a, b):
    return f"{100 * a / b:.1f}%" if a is not None and b else "-"


def fmt_date(d):
    if not d:
        return "-"
    if isinstance(d, date):
        return d.strftime("%d-%m-%Y")
    return str(d)


def close(a, b, tol_pct=0.01, tol_abs=1.0):
    """Within Rs 1 or 0.01%, to absorb rounding on printed bills."""
    return abs(a - b) <= max(tol_abs, abs(b) * tol_pct / 100)


def md_cell(s):
    return str(s if s is not None else "").replace("|", "/").replace("\n", " ")


# ---------- loading ----------

class Project:
    def __init__(self, folder: Path):
        self.folder = folder
        self.slug = folder.name
        self.errors, self.warnings = [], []
        self.meta = yaml.safe_load((folder / "project.yaml").read_text()) or {}
        self.items = self._load_boq()
        self.bills = self._load_bills()
        self._compute()

    def err(self, m):
        self.errors.append(m)

    def warn(self, m):
        self.warnings.append(m)

    def _load_boq(self):
        path = self.folder / "boq.csv"
        items = {}
        if not path.exists():
            self.err("boq.csv missing")
            return items
        for i, r in enumerate(csv.DictReader(path.open(encoding="utf-8-sig")), start=2):
            ref = (r.get("ref") or "").strip()
            if not ref:
                self.err(f"boq.csv line {i}: empty ref")
                continue
            if ref in items:
                self.err(f"boq.csv line {i}: duplicate ref {ref}")
            qty, rate, amount = num(r.get("qty")) or 0, num(r.get("rate")) or 0, num(r.get("amount"))
            if amount is None:
                amount = qty * rate
            elif not close(qty * rate, amount):
                self.warn(f"BOQ {ref}: qty x rate = {rs(qty * rate)} but amount = {rs(amount)}")
            item = dict(r, ref=ref, qty=qty, rate=rate, amount=amount,
                        orig_qty=qty, orig_amount=amount, revised=False,
                        qty_billed=0.0, amount_billed=0.0, damaged=None, remarks="")
            rq = num(r.get("revised_qty"))
            if rq is not None and rq != qty:
                item.update(qty=rq, amount=rq * rate, revised=True)
            items[ref] = item
        return items

    def _load_bills(self):
        bills = []
        bdir = self.folder / "bills"
        for y in sorted(bdir.glob("*.yaml")) if bdir.exists() else []:
            b = yaml.safe_load(y.read_text()) or {}
            b.setdefault("number", y.stem)
            b["qty"] = {}
            c = y.with_suffix(".csv")
            if c.exists():
                for r in csv.DictReader(c.open(encoding="utf-8-sig")):
                    ref = r["ref"].strip()
                    if ref not in self.items:
                        self.err(f"{y.stem}: item {ref} is not in the BOQ")
                        continue
                    b["qty"][ref] = num(r["qty_to_date"]) or 0
                    b.setdefault("site", {})[ref] = (num(r.get("damaged")), (r.get("remarks") or "").strip())
            bills.append(b)
        return bills

    # ---------- money ----------

    def _compute(self):
        c = self.meta.get("contract") or {}
        self.boq_total = sum(i["amount"] for i in self.items.values())
        self.boq_original = sum(i["orig_amount"] for i in self.items.values())
        self.has_revisions = any(i["revised"] for i in self.items.values())
        self.factor = 1.0
        for a in c.get("adjustments") or []:
            self.factor *= 1 + (num(a.get("percent")) or 0) / 100
        original_computed = self.boq_original * self.factor
        stated = num(c.get("contract_value"))
        if stated is not None and not close(original_computed, stated, tol_abs=2):
            self.warn(f"Contract value stated {rs(stated)} but BOQ x adjustments = {rs(original_computed)}")
        self.original_value = stated if stated is not None else original_computed
        # value used for billed / pending: the revised BOQ when quantities were changed
        self.contract_value = (self.boq_total * self.factor) if self.has_revisions else self.original_value

        self.billed = 0.0
        self.withheld = 0.0
        self.other_ded = 0.0
        self.retention = self.tax = self.net_certified = 0.0
        prev_qty = {}
        for b in self.bills:
            s = b.get("stated") or {}
            d = s.get("deductions") or {}
            if b.get("type", "measured") == "measured" and b["qty"]:
                computed = sum(q * self.items[r]["rate"] for r, q in b["qty"].items()) * self.factor
                b["computed_gross_to_date"] = computed
                sg = num(s.get("gross_to_date"))
                if sg is not None and not close(computed, sg, tol_abs=5):
                    self.warn(f"{b['number']}: item quantities give {rs(computed)}, bill states {rs(sg)}")
                for r, q in b["qty"].items():
                    if q > self.items[r]["qty"] + 1e-9:
                        self.warn(f"{b['number']}: {r} billed {q:g} {self.items[r]['unit']} exceeds BOQ qty {self.items[r]['qty']:g}")
                b["this_qty"] = {r: q - prev_qty.get(r, 0) for r, q in b["qty"].items()}
                prev_qty = b["qty"]
            gross = num(s.get("gross_to_date"))
            if gross is None:
                gross = b.get("computed_gross_to_date", 0.0)
            b["gross_to_date"] = gross
            if gross < self.billed:
                self.warn(f"{b['number']}: gross to date is lower than the previous bill")
            self.billed = gross
            # work measured but held back (e.g. NLC pays 70% against check requests, 30% later)
            self.withheld = num(s.get("withheld_to_date")) or 0
            b["other_ded"] = sum(num(v) or 0 for k, v in d.items() if k not in ("retention", "income_tax"))
            td = s.get("to_date")
            if td:   # bill carries running totals: use them instead of adding up bills
                self.retention = num(td.get("retention")) or 0
                self.tax = num(td.get("income_tax")) or 0
                self.other_ded = num(td.get("other_deductions")) or 0
                self.net_certified = (num(td.get("previous_payments")) or 0) + (num(s.get("net_payable")) or 0)
            else:
                self.retention += num(d.get("retention")) or 0
                self.tax += num(d.get("income_tax")) or 0
                self.other_ded += b["other_ded"]
                self.net_certified += num(s.get("net_payable")) or 0

        # item progress comes from the latest measured bill
        last = next((b for b in reversed(self.bills) if b["qty"]), None)
        self.milestone_pct = None
        lastm = self.bills[-1] if self.bills and self.bills[-1].get("type") == "milestone" else None
        if lastm and num(lastm.get("milestone_percent_to_date")) is not None:
            # paid by milestone: spread the % billed over every item, pro rata
            self.milestone_pct = num(lastm["milestone_percent_to_date"])
            for it in self.items.values():
                it["qty_billed"] = it["qty"] * self.milestone_pct / 100
                it["amount_billed"] = it["amount"] * self.milestone_pct / 100
        elif last:
            for r, q in last["qty"].items():
                self.items[r]["qty_billed"] = q
                self.items[r]["amount_billed"] = q * self.items[r]["rate"]
            for r, (dmg, rem) in (last.get("site") or {}).items():
                self.items[r]["damaged"], self.items[r]["remarks"] = dmg, rem

        self.item_billing = self.milestone_pct is not None or any(b["qty"] for b in self.bills)
        self.pending = self.contract_value - self.billed
        self.received = sum(num(p.get("amount")) or 0 for p in self.meta.get("payments_received") or [])
        self.outstanding = self.net_certified - self.received

        self.certified = self.billed - self.withheld
        nums = [b["number"] for b in self.bills]
        first = re.match(r"^(?:IPC|RAR|INV)-?0*(\d+)$", nums[0]) if nums else None
        if first and int(first.group(1)) > 1 and not (self.bills[0].get("stated") or {}).get("to_date"):
            self.warn(f"Bills before {nums[0]} are not entered; retention, tax and net certified cover entered bills only")

    def summary(self):
        m = self.meta
        return {
            "slug": self.slug, "id": m.get("id"), "name": m.get("short_name") or m.get("name"),
            "title": label(self), "no_data": no_data(self), "data_pending": m.get("data_pending"),
            "client": m.get("client"), "status": m.get("status"), "our_role": m.get("our_role"),
            "erpnext_project": m.get("erpnext_project"),
            "original_contract_value": round(self.original_value),
            "contract_value": round(self.contract_value), "boq_total": round(self.boq_total),
            "programme": m.get("programme"), "programme_slug": m.get("programme_slug"),
            "wiki_section": section_of(self),
            "billed_to_date": round(self.billed), "pending_to_bill": round(self.pending),
            "withheld": round(self.withheld), "other_deductions": round(self.other_ded),
            "retention_held": round(self.retention), "income_tax_deducted": round(self.tax),
            "net_certified": round(self.net_certified), "received": round(self.received),
            "outstanding": round(self.outstanding),
            "bills": [b["number"] for b in self.bills], "items": len(self.items),
            "errors": self.errors, "warnings": self.warnings,
        }


# ---------- wiki ----------

RED = "\U0001F534"   # red circle: project with no data yet


def no_data(p):
    """True when nothing has been entered yet: no BOQ items and no bills."""
    return not p.items and not p.bills


def label(p, long=False):
    """Display name, with the red marker when the project has no data."""
    n = (p.meta.get("name") if long else None) or p.meta.get("short_name") or p.meta.get("name")
    return f"{RED} {n}" if no_data(p) else n


def project_page(p: Project):
    m, c, t = p.meta, p.meta.get("contract") or {}, p.meta.get("terms") or {}
    if no_data(p):
        return placeholder_page(p)
    L = [f"# {m.get('name')}", ""]
    L += ["| | |", "|---|---|"]
    for k, v in [("Project ID", m.get("id")), ("Programme", m.get("programme")), ("Status", m.get("status")), ("Client", m.get("client")),
                 ("Client office", m.get("client_office")), ("End client", m.get("end_client")), ("Contractor", m.get("contractor")),
                 ("Our role", m.get("our_role")), ("Division", m.get("division")),
                 ("ERPNext project", m.get("erpnext_project")), ("Location", m.get("location")),
                 ("Contract no.", c.get("number")), ("Tender no.", c.get("tender_number")),
                 ("Agreement date", fmt_date(c.get("agreement_date"))),
                 ("Commencement", fmt_date(c.get("commencement_date"))),
                 ("Completion", fmt_date(c.get("completion_date")))]:
        if v not in (None, "", "-"):
            L.append(f"| {k} | {md_cell(v)} |")

    L += ["", "## Money (PKR)", "", "| | Amount | % of contract |", "|---|---:|---:|",
          f"| BOQ total{' (revised)' if p.has_revisions else ''} | {rs(p.boq_total)} | |"]
    for a in c.get("adjustments") or []:
        L.append(f"| + {md_cell(a.get('name'))} @ {a.get('percent')}% | | |")
    if num(c.get("agreement_value")) is not None:
        L.append(f"| Agreement value as signed (agreement rates) | {rs(num(c.get('agreement_value')))} | |")
    if p.has_revisions:
        orig_label = "Agreement quantities at current (RAR) rates" if c.get("agreement_value") else "Original contract value"
        L += [f"| {orig_label} | {rs(p.original_value)} | |",
              f"| Change from reduced qty / extra work | {rs(p.contract_value - p.original_value)} | |"]
    L += [f"| **Contract value{' (revised)' if p.has_revisions else ''}** | **{rs(p.contract_value)}** | 100% |",
          f"| Billed to date (gross) | {rs(p.billed)} | {pct(p.billed, p.contract_value)} |",
          f"| **Pending to bill** | **{rs(p.pending)}** | {pct(p.pending, p.contract_value)} |"]
    if p.withheld:
        L += [f"| Withheld from billed work (paid later) | {rs(p.withheld)} | {pct(p.withheld, p.contract_value)} |",
              f"| Certified for payment (billed - withheld) | {rs(p.certified)} | {pct(p.certified, p.contract_value)} |"]
    L += [f"| Retention held | {rs(p.retention)} | |",
          f"| Income tax deducted | {rs(p.tax)} | |"]
    if p.other_ded:
        L.append(f"| Other deductions (recoveries) | {rs(p.other_ded)} | |")
    L += [
          f"| Net certified | {rs(p.net_certified)} | |",
          f"| Received | {rs(p.received)} | |",
          f"| Outstanding (net certified - received) | {rs(p.outstanding)} | |"]

    L += ["", "## Bills", ""]
    if p.bills:
        L += ["| Bill | Title | Measured | Status | Gross to date | Withheld to date | This bill | Retention | Tax | Other deductions | Net payable |",
              "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|"]
        for b in p.bills:
            s = b.get("stated") or {}
            d = s.get("deductions") or {}
            L.append(f"| {b['number']} | {md_cell(b.get('title'))} | {fmt_date(b.get('measurement_date'))} | "
                     f"{b.get('status', '')} | {rs(b['gross_to_date'])} | {rs(num(s.get('withheld_to_date')))} | "
                     f"{rs(num(s.get('this_bill')))} | {rs(num(d.get('retention')))} | {rs(num(d.get('income_tax')))} | "
                     f"{rs(b['other_ded'] or None)} | {rs(num(s.get('net_payable')))} |")
    else:
        L.append("No bills yet.")

    L += ["", "## Items", "",
          ("Billing is recorded as RAR totals only; item-level billed quantities have not been entered, so this table shows the agreement BOQ."
           if p.bills and not p.item_billing else
           f"Billed by milestone: {p.milestone_pct:g}% of the contract to date, shown pro rata on every item "
           "(not measured quantities). Amounts are at BOQ rates, before adjustments."
           if p.milestone_pct is not None else
           "Billed quantities are cumulative from the latest measured bill. Amounts are at BOQ rates, before adjustments."), ""]
    sections = {}
    for it in p.items.values():
        sections.setdefault(it.get("section") or "Items", []).append(it)
    if not p.items:
        L += ["_No items entered yet - details to follow._", ""]
    for sec, items in sections.items():
        tot = sum(i["amount"] for i in items)
        done = sum(i["amount_billed"] for i in items)
        site = any(i["damaged"] is not None or i["remarks"] for i in p.items.values())
        if p.bills and not p.item_billing:      # BOQ only: no item quantities billed
            L += [f"### {sec}", "", f"Section total {rs(tot)}", "",
                  "| Item | Description | Unit | Qty | Rate | Amount |", "|---|---|---|---:|---:|---:|"]
            L += [f"| {i['item_no'] or i['ref']} | {md_cell(i['description'])} | {i['unit']} | {i['qty']:,.2f} | "
                  f"{rs(i['rate'], 2)} | {rs(i['amount'])} |" for i in items] + [""]
            continue
        head = "| Item | Description | Unit |" + (" Orig. qty |" if p.has_revisions else "") + \
               " BOQ qty | Rate | Amount | Billed qty | Billed amount | Pending qty | Done |" + (" Damaged | Remarks |" if site else "")
        L += [f"### {sec}", "", f"Section total {rs(tot)} · billed {rs(done)} ({pct(done, tot)}) · pending {rs(tot - done)}", "",
              head, "|" + "|".join("---" if k < 3 or (site and k >= head.count("|") - 3) else "---:"
                                   for k in range(head.count("|") - 1)) + "|"]
        for i in items:
            row = f"| {i['item_no'] or i['ref']} | {md_cell(i['description'])} | {i['unit']} |"
            if p.has_revisions:
                row += f" {i['orig_qty']:,.2f} |"
            row += (f" {i['qty']:,.2f} | {rs(i['rate'], 2)} | {rs(i['amount'])} | {i['qty_billed']:,.2f} | "
                    f"{rs(i['amount_billed'])} | {i['qty'] - i['qty_billed']:,.2f} | {pct(i['qty_billed'], i['qty'])} |")
            if site:
                d = i["damaged"]
                row += f" {'' if d is None else f'{d:g}'} | {md_cell(i['remarks'])} |"
            L.append(row)
        L.append("")

    t_rows = [(k.replace("_", " ").capitalize(), v) for k, v in t.items() if v not in (None, "") and not isinstance(v, list)]
    if t_rows or t.get("payment_milestones"):
        L += ["## Terms", "", "| | |", "|---|---|"] + [f"| {k} | {md_cell(v)} |" for k, v in t_rows]
        if t.get("payment_milestones"):
            L += ["", "| Payment milestone | % |", "|---|---:|"]
            L += [f"| {md_cell(x['milestone'])} | {x['percent']}% |" for x in t["payment_milestones"]]
        L.append("")

    flags = (m.get("notes") or []) + [n for b in p.bills for n in (b.get("notes") or [])] + p.warnings
    if flags:
        L += ["## Notes and checks", ""] + [f"- {md_cell(n)}" for n in flags] + [""]
    if m.get("documents"):
        L += ["## Source documents", ""] + [f"- {md_cell(d)}" for d in m["documents"]] + [""]
    L.append(f"_Generated from `projects/{p.slug}/` on {date.today().strftime('%d-%m-%Y')}. Edit the data files, not this page._")
    return "\n".join(L) + "\n"


def page_link(p):
    """Wiki path of a project page relative to the Projects group."""
    ps = p.meta.get("programme_slug")
    return f"{ps}/{p.slug}" if ps else p.slug


def placeholder_page(p):
    """Short page for a project with no data yet: what is known and what is still needed."""
    m = p.meta
    L = [f"# {label(p, long=True)}", "",
         f"> {RED} **No data yet.** {md_cell(m.get('data_pending') or 'Details to follow.')}", "",
         "| | |", "|---|---|"]
    for k, v in [("Project ID", m.get("id")), ("Programme", m.get("programme")), ("Status", m.get("status")),
                 ("Client", m.get("client")), ("Our role", m.get("our_role")), ("Division", m.get("division")),
                 ("ERPNext project", m.get("erpnext_project")), ("Location", m.get("location"))]:
        if v not in (None, "", "-"):
            L.append(f"| {k} | {md_cell(v)} |")
    if m.get("notes"):
        L += ["", "## Notes", ""] + [f"- {md_cell(n)}" for n in m["notes"]]
    L += ["", "Contract value, items and bills will appear here once the documents are received; "
          "the red marker then clears.", "",
          f"_Generated from `projects/{p.slug}/` on {date.today().strftime('%d-%m-%Y')}. Edit the data files, not this page._"]
    return "\n".join(L) + "\n"


def programme_meta(pslug):
    """Optional projects/_programmes/<slug>.yaml: payments received for the whole programme, notes."""
    f = PROJECTS / "_programmes" / f"{pslug}.yaml"
    m = yaml.safe_load(f.read_text()) if pslug and f.exists() else {}
    m = m or {}
    m["unallocated"] = sum(num(x.get("amount")) or 0 for x in m.get("payments_received") or [])
    return m


def programme_page(name, ps):
    """Overview page for several agreements on one site; links are relative to the programme group."""
    g = lambda f: sum(f(p) for p in ps)
    pm = programme_meta(ps[0].meta.get("programme_slug"))
    L = [f"# {name}", "",
         f"{len(ps)} {pm.get('label', 'agreements')}. Client: {md_cell(ps[0].meta.get('client'))}."
         + (f" End client: {md_cell(ps[0].meta.get('end_client'))}." if ps[0].meta.get("end_client") else ""),
         "", f"All amounts in PKR. {RED} = no data entered yet.", ""]
    if pm.get("data_pending"):
        L += [f"> {RED} **Data needed for the whole account:** {md_cell(pm['data_pending'])}", ""]
    L += [
         f"| {'Project' if pm.get('label') == 'projects' else 'Agreement'} | Status | Contract value | Billed | % | Pending to bill | Withheld | Retention held | Net certified | Received | Outstanding |",
         "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for p in ps:
        m = p.meta
        L.append(f"| [{md_cell(label(p))}]({p.slug}) | {m.get('status', '')} | "
                 f"{rs(p.contract_value)} | {rs(p.billed)} | {pct(p.billed, p.contract_value)} | {rs(p.pending)} | "
                 f"{rs(p.withheld)} | {rs(p.retention)} | {rs(p.net_certified)} | {rs(p.received)} | {rs(p.outstanding)} |")
    cv, bl = g(lambda p: p.contract_value), g(lambda p: p.billed)
    L.append(f"| **Total** | | **{rs(cv)}** | **{rs(bl)}** | {pct(bl, cv)} | **{rs(g(lambda p: p.pending))}** | "
             f"**{rs(g(lambda p: p.withheld))}** | **{rs(g(lambda p: p.retention))}** | **{rs(g(lambda p: p.net_certified))}** | "
             f"**{rs(g(lambda p: p.received))}** | **{rs(g(lambda p: p.outstanding))}** |")
    if pm["unallocated"]:
        L.append(f"| Payments received for the whole account, not split by project | | | | | | | | | "
                 f"{rs(pm['unallocated'])} | ({rs(pm['unallocated'])}) |")
        L.append(f"| **Total after account payments** | | | | | | | | | **{rs(g(lambda p: p.received) + pm['unallocated'])}** | "
                 f"**{rs(g(lambda p: p.outstanding) - pm['unallocated'])}** |")
        L += ["", "| Payment | Date | Amount | Reference |", "|---|---|---:|---|"]
        for x in pm.get("payments_received") or []:
            L.append(f"| {md_cell(x.get('bill') or '')} | {fmt_date(x.get('date'))} | {rs(num(x.get('amount')))} | {md_cell(x.get('reference') or '')} |")
    if pm.get("notes"):
        L += ["", "## Account notes", ""] + [f"- {md_cell(n)}" for n in pm["notes"]]
    L += ["", f"## Open points by {'project' if pm.get('label') == 'projects' else 'agreement'}", ""]
    for p in ps:
        notes = ([f"{RED} No data yet: " + (p.meta.get("data_pending") or "details to follow.")] if no_data(p) else []) \
            + (p.meta.get("notes") or [])
        if notes:
            L += [f"**{md_cell(label(p))}**", ""]
            L += [f"- {md_cell(n)}" for n in notes] + [""]
    L.append(f"_Generated on {date.today().strftime('%d-%m-%Y')}. Each {'project' if pm.get('label') == 'projects' else 'agreement'} has its own page with items and bills._")
    return "\n".join(L) + "\n"


def programmes(projects):
    out = {}
    for p in projects:
        if p.meta.get("programme"):
            out.setdefault((p.meta["programme"], p.meta.get("programme_slug")), []).append(p)
    return out


# Wiki sections: a project's `wiki_section` in project.yaml picks one (default: projects).
SECTIONS = {
    "projects": {"title": "Projects", "index": "index.md"},
    "design": {"title": "Design Projects (designscape)", "index": "design-index.md"},
}


def section_of(p):
    return p.meta.get("wiki_section") or "projects"


def index_page(projects, title="Projects"):
    L = [f"# {title}", "", f"All amounts in PKR. {RED} = no data entered yet.", "",
         "| Project | Client | Status | Contract value | Billed | % | Pending to bill | Retention held | Outstanding |",
         "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    tot = dict(cv=0, b=0, p=0, r=0, o=0)

    def row(p):
        m = p.meta
        name = md_cell(label(p))
        if m.get("programme"):
            name = "└ " + name
        return (f"| [{name}]({page_link(p)}) | {md_cell(m.get('client'))} | "
                f"{m.get('status', '')} | {rs(p.contract_value)} | {rs(p.billed)} | {pct(p.billed, p.contract_value)} | "
                f"{rs(p.pending)} | {rs(p.retention)} | {rs(p.outstanding)} |")

    # agreements in one programme (several contracts on one site) are listed together under a subtotal
    groups = {}
    for p in projects:
        groups.setdefault(p.meta.get("programme") or "", []).append(p)
    keys = sorted({p.meta.get("programme") or p.slug for p in projects}, key=str.lower)
    for key in keys:
        if key in groups and key:
            ps = groups[key]
            g = lambda f: sum(f(p) for p in ps)
            cv, bl = g(lambda p: p.contract_value), g(lambda p: p.billed)
            pslug = ps[0].meta.get("programme_slug")
            unalloc = programme_meta(pslug)["unallocated"]
            tot["o"] -= unalloc
            gname = (f"{RED} " if all(no_data(p) for p in ps) else "") + key
            title = f"[{md_cell(gname)}]({pslug}/overview)" if pslug else md_cell(gname)
            L.append(f"| **{title}** ({len(ps)} {programme_meta(pslug).get('label', 'agreements')}) | {md_cell(ps[0].meta.get('client'))} | | "
                     f"**{rs(cv)}** | **{rs(bl)}** | {pct(bl, cv)} | **{rs(g(lambda p: p.pending))}** | "
                     f"**{rs(g(lambda p: p.retention))}** | **{rs(g(lambda p: p.outstanding) - unalloc)}** |")
        else:
            ps = [p for p in groups.get("", []) if p.slug == key]
        for p in ps:
            L.append(row(p))
            tot["cv"] += p.contract_value; tot["b"] += p.billed; tot["p"] += p.pending
            tot["r"] += p.retention; tot["o"] += p.outstanding
    if not projects:
        L.append("| _No projects entered yet._ | | | | | | | | |")
    L.append(f"| **Total** | | | **{rs(tot['cv'])}** | **{rs(tot['b'])}** | {pct(tot['b'], tot['cv'])} | "
             f"**{rs(tot['p'])}** | **{rs(tot['r'])}** | **{rs(tot['o'])}** |")
    L += ["", f"_Generated on {date.today().strftime('%d-%m-%Y')}._"]
    return "\n".join(L) + "\n"


def main():
    check_only = "--check" in sys.argv
    projects = [Project(d) for d in sorted(PROJECTS.iterdir())
                if d.is_dir() and not d.name.startswith(("_", ".")) and (d / "project.yaml").exists()]
    bad = False
    for p in projects:
        print(f"{p.slug}: contract {rs(p.contract_value)}, billed {rs(p.billed)}, pending {rs(p.pending)}")
        for e in p.errors:
            print(f"  ERROR   {e}"); bad = True
        for w in p.warnings:
            print(f"  warning {w}")
    if check_only:
        sys.exit(1 if bad else 0)

    (WIKI / "projects").mkdir(parents=True, exist_ok=True)
    (WIKI / "_data").mkdir(parents=True, exist_ok=True)
    for key, sec in SECTIONS.items():
        (WIKI / sec["index"]).write_text(index_page([p for p in projects if section_of(p) == key], sec["title"]))
    for p in projects:
        (WIKI / "projects" / f"{p.slug}.md").write_text(project_page(p))
    (WIKI / "programmes").mkdir(parents=True, exist_ok=True)
    for (name, pslug), ps in programmes(projects).items():
        if pslug:
            (WIKI / "programmes" / f"{pslug}.md").write_text(programme_page(name, ps))
    (WIKI / "_data" / "portfolio.json").write_text(json.dumps([p.summary() for p in projects], indent=2) + "\n")
    print(f"Wrote {len(projects)} project pages to {WIKI.relative_to(ROOT)}/")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
