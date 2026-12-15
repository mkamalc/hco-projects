# Horti Group project database

One folder per project, in plain text, so every change is reviewed in git and the
wiki is generated from it. For each project it answers: **what is the contract worth,
how much has been billed, how much is pending, and what items are in it.**

```
projects/
  _template/                     copy this to start a new project
  <project-slug>/
    project.yaml                 contract header, terms, payments received
    boq.csv                      every BOQ item: ref, section, item_no, description, unit, qty, rate, amount
    bills/IPC-01.yaml            one per bill: figures as printed on the payment certificate
    bills/IPC-01.csv             ref, qty_to_date  (cumulative quantities, measured bills only)
tools/build.py                   validates everything and writes wiki/
tools/push_wiki.py               pushes wiki/ pages to the ERP's Frappe Wiki
wiki/                            generated — do not edit by hand
```

## Adding a project (from the contract)

1. `cp -r projects/_template projects/<client-site-year>` (lower-case, hyphens).
2. Fill `project.yaml` from the agreement: client, contract/tender no., dates,
   contract value, tax or premium (`adjustments`), retention, guarantees, payment milestones.
3. Enter the price schedule in `boq.csv`, one row per billable item.
   `ref` must be unique in the project; when a client restarts numbering per
   section (NHA "Bill#1 NSI-1", "Bill#2 NSI-1"), prefix it: `B1/NSI-1`.
   Keep `amount` exactly as printed; the build warns where qty × rate disagrees.
4. If quantities are later reduced, increased or extra work is added, keep the
   original `qty`/`amount` and put the new quantity in an optional `revised_qty`
   column. Extra work is a row with `qty` 0 and `revised_qty` 1. Contract value and
   pending then use the revised quantities; the original value is still shown.
5. `python3 tools/build.py` — it checks that BOQ total × adjustments = contract value.

## Adding a bill (IPC / running bill)

1. Copy `bills/IPC-01.yaml` → `bills/IPC-0N.yaml`. Copy the payment-certificate
   figures into `stated:` (gross to date, previous, this bill, retention, tax, net).
2. For measured bills, list each item's **cumulative** quantity to date in
   `bills/IPC-0N.csv` (only items with quantity). Optional `damaged` and `remarks`
   columns carry site status (e.g. plants damaged, held for client go-ahead). The build recomputes the gross
   from these and warns if it doesn't match the bill.
3. For monthly service contracts (e.g. CBD Route 47), the BOQ has one line
   `Month × rate`; each invoice is a bill whose CSV gives the months billed to date.
4. For milestone bills (e.g. PEF: 15 / 40 / 35 / 10 %), set `type: milestone` and
   leave the CSV out.
5. When money arrives, add it under `payments_received` in `project.yaml`.

## Subcontracts billed through RARs (e.g. NLC)

- Several agreements on one site: one folder each, all with the same `programme:`
  in `project.yaml`. The summary lists them together under a subtotal.
- Price the BOQ at the rate actually paid (the RAR rate), and keep the agreement
  rate in the item's `notes`. Put the signed amount in `contract.agreement_value`.
- In a bill's `stated:` block, `gross_to_date` is the 100% work measured,
  `withheld_to_date` the part held back (NLC's 30%), and `to_date:` the running
  totals printed on the RAR (`retention`, `other_deductions`, `previous_payments`).
  Any deduction other than retention and income tax (electricity, contingent-bill
  recovery) goes under `deductions:` with its own name.

## What the build calculates

| Figure | From |
|---|---|
| Contract value | `contract.contract_value` (checked against BOQ × adjustments) |
| Billed to date | latest bill's gross to date |
| Pending to bill | contract value − billed to date |
| Retention held, income tax, net certified | sum over entered bills |
| Outstanding | net certified − payments received |
| Item progress | latest measured bill's cumulative qty vs BOQ qty |

Run `python3 tools/build.py --check` before committing; it exits non-zero on errors
(unknown item refs, duplicate refs, missing BOQ).

## Design projects

designscape studio work goes under its own heading on the wiki (Projects space → Design
Projects). Set `wiki_section: design` in the project's `project.yaml`; everything
else is the same. Its summary is built to `wiki/design-index.md`.

## Projects with no data yet (🔴)

A project with no BOQ items and no bills shows a red 🔴 in its title, the summaries and
the wiki sidebar, with the line from `data_pending:` in `project.yaml` (what is missing
and who is getting it). Adding a `boq.csv` row or a bill clears the marker on the next
build and push. Account-level gaps (e.g. a missing client ledger) go in
`projects/_programmes/<slug>.yaml` as `data_pending:`.

## Staff changes on the wiki

Staff can suggest edits on the wiki; an approver merges them. The pages are generated
from this repo, so an approved change must also be made in the data files here, or the
next push would undo it. `push_wiki.py` therefore skips any page last edited by someone
else and lists it. Copy the change into the data, rebuild, then push with `--force`.

## Publishing to the wiki

```
python3 tools/build.py
python3 tools/push_wiki.py            # dry run
python3 tools/push_wiki.py --apply    # needs FRAPPE_URL, FRAPPE_API_KEY, FRAPPE_API_SECRET
```

Pages live in the `Wiki Document` doctype under the Reports space: group `projects`, with `portfolio-summary` and one page per project. Re-running updates them in place; new ones are created unpublished.

## Conventions

- PKR throughout. Dates `YYYY-MM-DD` in data files; the wiki shows `DD-MM-YYYY`.
- Customer and project names as they appear in ERPNext; put the ERPNext Project in `erpnext_project`.
- Don't commit source PDFs (they carry CNIC copies). Note where they're stored under `documents`.
