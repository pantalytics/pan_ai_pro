# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""A scan is a run of kind `scan`: same queue, claim, heartbeat, cost and
Activity list as every other run, another loop (runtime/scan.py)."""

from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..compat import params
from ..defaults import SCANS_PER_DAY
from ..hosts import keyed

SCANNER = "pan_ai_pro.agent_scanner"


class Agent(models.Model):
    _inherit = "pan_ai.agent"

    @api.model
    def _install_scanner(self):
        """The Document scanner, made once (data/scanner.xml calls this on every
        install and upgrade) and made again when somebody deleted it."""
        scanner = self.env.ref(SCANNER, raise_if_not_found=False)
        if scanner:
            return scanner
        Model = self.env["pan_ai.model"]
        wanted = "pan_ai_pro.model_claude_sonnet"
        if keyed(self.env) == ["eurouter"]:
            wanted = "pan_ai_pro.model_eu_claude_sonnet"
        model = self.env.ref(wanted, raise_if_not_found=False)
        scanner = self.sudo().create(
            {
                "name": "Document scanner",
                "description": "Reads bills, receipts and CVs.",
                "sequence": 90,
                "is_scanner": True,
                "sponsor_id": False,
                "model_id": (model or Model.first()).id,
                "instructions": False,
                "temperature": 0.0,
                # A bill of a hundred lines is a long answer.
                "max_tokens": 16000,
                "total_tokens_limit": 400000,
                "request_limit": 3,
                "time_limit": 120,
            }
        )
        self.env["ir.model.data"].sudo()._update_xmlids(
            [{"xml_id": SCANNER, "record": scanner, "noupdate": True}]
        )
        return scanner


class Run(models.Model):
    _inherit = "pan_ai.run"

    scan_data = fields.Json(
        groups=fields.NO_ACCESS,
        prefetch=False,
        help="What a scan read and the record does not show; goes with the run.",
    )

    def _run_now(self, where):
        self.ensure_one()
        if self.kind != "scan":
            return super()._run_now(where)
        from ..runtime import scan

        token = self._claim()
        if token:
            scan.run_scan(self, token, where)
        return bool(token)

    def _stuck_after(self):
        # A scan nobody picked up yet stands in a queue, behind the chats.
        if self.kind == "scan" and not self.heartbeat_at:
            return 24 * 3600
        return super()._stuck_after()

    def action_open_scanned(self):
        self.ensure_one()
        record = self.thread_id.sudo(False).record()
        if record is None:
            raise UserError(_("The record was deleted."))
        return {
            "type": "ir.actions.act_window",
            "res_model": record._name,
            "res_id": record.id,
            "views": [(False, "form")],
        }

    @api.model
    def _scan(self, record, caller, by_hand):
        """Queue a scan of `record` with the rights of `caller`. By hand a
        refusal is raised, for the person who pressed; otherwise it becomes a
        failed run, because the mail or the upload must go on. No `caller`
        (a mail, the website, nobody picked) is such a refusal."""
        agent = self.env["pan_ai.agent"]._install_scanner().sudo()
        refused = code = None
        try:
            if not caller:
                raise UserError(_("Nobody is set under Scan as in Settings."))
            if not agent.active:
                raise UserError(_("The agent %s is archived.", agent.name))
            self._check_may_start(agent, caller, "scan")
            run_user = agent.run_user(caller)
            if not by_hand:
                code = "limit"
                self._check_scans_today()
        except UserError as error:
            if by_hand:
                raise
            refused, run_user = str(error), caller or self.env.user
        thread = self._scan_thread(record, agent, run_user)
        values = {
            "thread_id": thread.id,
            "user_id": run_user.id,
            "caller_id": caller.id if caller else False,
            "kind": "scan",
        }
        if refused:
            values |= {
                "status": "failed",
                "error": refused[:250],
                "error_code": code or "build",
                "finished_at": fields.Datetime.now(),
            }
        run = self.sudo().create(values)
        record.invalidate_recordset(
            ["pan_ai_scan_state", "pan_ai_can_scan", "pan_ai_scan_points"], flush=False
        )
        if not refused:
            self._wake_worker()
        return run

    @api.model
    def _check_scans_today(self):
        """The ceiling on scans nobody asked for: a flooded mailbox."""
        limit = params(self.env).get_int("pan_ai.scans_per_day", SCANS_PER_DAY)
        since = fields.Datetime.now() - timedelta(days=1)
        today = [("kind", "=", "scan"), ("requests", ">", 0), ("started_at", ">=", since)]
        waiting = [("kind", "=", "scan"), ("status", "=", "running")]
        if limit and self.sudo().search_count(today) + self.sudo().search_count(waiting) >= limit:
            raise UserError(_("The limit of %s scans a day is reached.", limit))

    @api.model
    def _scan_thread(self, record, agent, user):
        """One conversation per record, so its scans stand together."""
        Thread = self.env["pan_ai.thread"].sudo()
        thread = Thread.search(
            [("kind", "=", "scan"), ("res_model", "=", record._name), ("res_id", "=", record.id)],
            limit=1,
        )
        values = {
            "name": record._pan_ai_scan_title(),
            "agent_id": agent.id,
            "user_id": user.id,
            "last_activity": fields.Datetime.now(),
        }
        if thread:
            thread.write(values)
            return thread
        return Thread.create(
            {**values, "kind": "scan", "res_model": record._name, "res_id": record.id}
        )
