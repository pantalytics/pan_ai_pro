# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""How well a scan reads, on documents whose truth is known: the real prompt,
schema, model and host of the Document scanner. It costs money (about EUR
0.01 a bill) and needs a database with AI Pro, the scanning modules and a key.

    SCAN_SET=/data/en16931 SCAN_LIMIT=5 odoo shell -d <database> --no-http \\
        < scripts/scan_benchmark.py

SCAN_SET is a folder with truth.jsonl and the files it names, as in the public
repository pantalytics/odoo-iap-benchmark (en16931 and donut are bills, sroie
is receipts: add SCAN_KIND=receipt). SCAN_LIMIT is how many documents, all by
default. The answers land in SCAN_OUT (default: scan_answers.jsonl). Nothing
is written to the database.
"""

import asyncio
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

from odoo.addons.pan_ai_pro.runtime import document, scan

FIELDS = {
    "bill": {
        "vendor_name": "vendor_name",
        "vendor_vat": "vendor_vat",
        "invoice_ref": "number",
        "invoice_date": "bill_date",
        "due_date": "due_date",
        "currency": "currency",
        "untaxed": "total_untaxed",
        "tax": "total_tax",
        "total": "total",
        "iban": "bank_accounts",
    },
    "receipt": {
        "vendor_name": "vendor_name",
        "invoice_date": "receipt_date",
        "total": "total",
    },
}
MODELS = {"bill": "account.move", "receipt": "hr.expense"}


def bare(value):
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def right(name, truth, answer):
    if isinstance(truth, (int, float)):
        return answer is not None and abs(abs(answer) - abs(truth)) < 0.01
    if isinstance(answer, list):
        return bare(truth) in [bare(item) for item in answer]
    if name == "vendor_name":  # with or without the legal form or the address
        a, b = bare(truth), bare(answer or "")
        return bool(b) and (a.startswith(b) or b.startswith(a))
    return bare(truth) == bare(answer or "")


def rates(truth, answer):
    """The tax rate of every line, in order."""
    if "lines" not in answer or not truth.get("lines"):
        return None
    wanted = [round(line.get("tax_rate") or 0, 2) for line in truth["lines"]]
    return wanted == [round(line.get("tax_percent") or 0, 2) for line in answer["lines"]]


def main(env):
    folder = Path(os.environ["SCAN_SET"])
    kind = os.environ.get("SCAN_KIND", "bill")
    limit = int(os.environ.get("SCAN_LIMIT", "0")) or None
    rows = [json.loads(line) for line in (folder / "truth.jsonl").read_text().splitlines()][:limit]
    scanner = env.ref("pan_ai_pro.agent_scanner")
    record = env[MODELS[kind]].new({})
    agent = scan._agent(SimpleNamespace(agent_id=scanner), record)
    print(f"{len(rows)} documents to {scanner.model_id.name}")
    score, cost, failed = {}, 0.0, 0
    with open(os.environ.get("SCAN_OUT", "scan_answers.jsonl"), "w") as out:
        for truth in rows:
            raw = (folder / truth["file"]).read_bytes()
            file = env["ir.attachment"].new({"name": truth["file"]})
            file = SimpleNamespace(env=file.env, raw=raw)
            try:
                result = asyncio.run(agent.run(["The document:", document.read(file)]))
            except Exception as error:  # noqa: BLE001 - one document, the rest goes on
                failed += 1
                print(truth["id"], "failed:", type(error).__name__, str(error)[:200])
                continue
            answer = scan.dump(result.output)
            out.write(json.dumps({"id": truth["id"], "answer": answer}) + "\n")
            for message in result.all_messages():
                details = getattr(message, "provider_details", None) or {}
                cost += details.get("cost") or 0.0
            checks = {
                name: right(name, truth[name], answer[field])
                for name, field in FIELDS[kind].items()
                if truth.get(name) is not None
            }
            if (lines := rates(truth, answer)) is not None:
                checks["tax rate of every line"] = lines
            for name, good in checks.items():
                done = score.setdefault(name, [0, 0])
                done[0] += good
                done[1] += 1
            wrong = [name for name, good in checks.items() if not good]
            print(truth["id"], "ok" if not wrong else "wrong: " + ", ".join(wrong))
    for name, (good, total) in score.items():
        print(f"{name:25} {good:4} of {total:4}  {good / total:6.1%}")
    print(f"failed {failed}, cost USD {cost:.4f}")


main(env)  # noqa: F821 - odoo shell has it
