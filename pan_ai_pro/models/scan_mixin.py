# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""What a record needs to be filled from its document. A bridge module
inherits this next to its model and says: which setting, which schema, how to
fill and what to point out.

Nothing is stored on the record. The state is its last scan run's; the points
compare what that run read with the record as it is now.
"""

import logging
from datetime import timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_date

_logger = logging.getLogger(__name__)


class ScanMixin(models.AbstractModel):
    _name = "pan_ai.scan.mixin"
    _description = "Record filled from a scanned document"

    # The company's field with the mode, and whether a Word file is accepted.
    _pan_ai_scan_setting = None
    _pan_ai_scan_word = False

    pan_ai_scan_state = fields.Selection(
        [("running", "Scanning"), ("failed", "Not scanned"), ("done", "Scanned")],
        string="Scan",
        compute="_compute_pan_ai_scan_state",
    )
    pan_ai_can_scan = fields.Boolean(string="Can be scanned", compute="_compute_pan_ai_scan_state")
    pan_ai_scan_points = fields.Html(
        string="To check", compute="_compute_pan_ai_scan_points", sanitize=False
    )

    # ---- what a bridge module says ---------------------------------------

    def _pan_ai_scan_open(self):
        """May a scan still fill this record?"""
        raise NotImplementedError

    def _pan_ai_scan_title(self):
        raise NotImplementedError

    def _pan_ai_scan_schema(self):
        """A `runtime.scan_types.Document` class."""
        raise NotImplementedError

    def _pan_ai_scan_prompt(self):
        raise NotImplementedError

    def _pan_ai_scan_fill(self, output):
        """Fill what is empty; return what to keep for the points, JSON."""
        raise NotImplementedError

    def _pan_ai_scan_check(self, data):
        """The points: a list of short texts, from what was kept."""
        return []

    # ---- the state ---------------------------------------------------------

    def _pan_ai_scan_runs(self):
        """{record id: its last scan run}, for people who may see the record."""
        ids = self._origin.ids
        runs = (
            self.env["pan_ai.run"]
            .sudo()
            .search(
                [
                    ("thread_id.kind", "=", "scan"),
                    ("thread_id.res_model", "=", self._name),
                    ("thread_id.res_id", "in", ids),
                ]
            )
            if ids
            else self.env["pan_ai.run"].sudo()
        )
        last = {}
        for run in runs:  # newest first
            last.setdefault(run.thread_id.res_id, run)
        return last

    def _pan_ai_scan_mode(self):
        self.ensure_one()
        return (self.company_id or self.env.company).sudo()[self._pan_ai_scan_setting]

    def _pan_ai_scan_attachment(self):
        """The file to scan: the one Odoo shows beside the record, else the
        first that can be scanned."""
        self.ensure_one()
        from ..runtime.document import DOCX, SCANNABLE

        types = (*SCANNABLE, DOCX) if self._pan_ai_scan_word else SCANNABLE
        files = self.env["ir.attachment"].search(
            [("res_model", "=", self._name), ("res_id", "=", self._origin.id)], order="id"
        )
        main = files & self.message_main_attachment_id
        return next((f for f in (*main, *files) if f.mimetype in types), files.browse())

    def _compute_pan_ai_scan_state(self):
        last = self._pan_ai_scan_runs()
        names = {"running": "running", "failed": "failed", "ok": "done"}
        for record in self:
            run = last.get(record._origin.id)
            record.pan_ai_scan_state = names.get(run.status) if run else False
            record.pan_ai_can_scan = bool(
                record._origin.id
                and record.pan_ai_scan_state != "running"
                and record._pan_ai_scan_open()
                and record._pan_ai_scan_mode() != "no"
                and record._pan_ai_scan_attachment()
            )

    def _compute_pan_ai_scan_points(self):
        last = self._pan_ai_scan_runs()
        for record in self:
            run = last.get(record._origin.id)
            points = []
            if run and record._pan_ai_scan_open():
                if run.status == "failed":
                    points.append(_("Not scanned: %s", run.error or ""))
                elif run.status == "ok" and run.scan_data:
                    points = record._pan_ai_scan_check(run.scan_data)
            record.pan_ai_scan_points = (
                Markup("<ul class='mb-0 ps-3'>%s</ul>")
                % Markup("").join(Markup("<li>%s</li>") % point for point in points)
                if points
                else False
            )

    def unlink(self):
        """What a scan kept goes with the record (a CV above all); the run
        stays, for its cost."""
        name, ids = self._name, self.ids
        result = super().unlink()
        self.env["pan_ai.run"].sudo().search(
            [
                ("thread_id.kind", "=", "scan"),
                ("thread_id.res_model", "=", name),
                ("thread_id.res_id", "in", ids),
            ]
        ).scan_data = False
        return result

    # ---- starting ------------------------------------------------------------

    def action_pan_ai_scan(self):
        """The Scan button, and Scan in the list's Action menu."""
        self.check_access("write")
        ready = self.filtered("pan_ai_can_scan")
        if not ready:
            raise UserError(_("There is nothing to scan."))
        for record in ready:
            self.env["pan_ai.run"]._scan(record, self.env.user, by_hand=True)
        return True

    def _pan_ai_scan_auto(self):
        """A document came in. Never raises: whatever is wrong with scanning,
        the mail or the upload that brought it goes on. True when a scan
        was started."""
        started = False
        for record in self:
            try:
                with self.env.cr.savepoint():
                    if record._pan_ai_scan_wanted():
                        self.env["pan_ai.run"]._scan(
                            record, record._pan_ai_scan_caller(), by_hand=False
                        )
                        started = True
            except Exception:  # noqa: BLE001 - see the docstring
                _logger.exception("[AI Pro] could not queue a scan of %s", record)
        return started

    def _pan_ai_scan_wanted(self):
        self.ensure_one()
        return (
            self._pan_ai_scan_mode() == "auto"
            and self._pan_ai_scan_open()
            and not self._pan_ai_scan_runs()
        )

    def _pan_ai_scan_caller(self):
        """Who uploaded it; for a mail or the website, the company's choice."""
        user = self.env.user
        if user.active and not user.share and not user._is_superuser():
            return user
        user = (self.company_id or self.env.company).sudo().pan_ai_scan_user_id
        # As themselves: a visitor of the website may not ask for their groups.
        return user.with_user(user) if user else user

    @api.model
    def _pan_ai_scan_uncertain(self, data, labels):
        """The point for values the model was not sure of. `labels`: {name in
        the schema: field name}, so the words are the form's own."""
        names = [
            self._fields[field]._description_string(self.env)
            for name, field in labels.items()
            if name in (data.get("uncertain") or [])
        ]
        return [_("Hard to read: %s", ", ".join(dict.fromkeys(names)))] if names else []

    @api.model
    def _pan_ai_scan_missing(self, data, labels):
        """The point for what the document did not give and nobody filled."""
        names = [
            self._fields[field]._description_string(self.env)
            for name, field in labels.items()
            if not data.get(name) and not self[field]
        ]
        return [_("Not found: %s", ", ".join(dict.fromkeys(names)))] if names else []

    def _pan_ai_scan_money(self, data, amount):
        """An amount of the document, in the document's currency."""
        currency = self.currency_id
        if data["currency"] and data["currency"] != currency.name:
            return f"{data['currency']} {amount:.2f}"
        return currency.format(amount)

    @api.model
    def _pan_ai_scan_future(self, day):
        """The point for a document dated after today: misread, or made up."""
        if day and day > str(fields.Date.context_today(self) + timedelta(days=1)):
            return [_("Date in the future: %s", format_date(self.env, day))]
        return []
