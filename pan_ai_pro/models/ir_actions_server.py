# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""Server actions and the agent.

Two directions. A server action as a tool: `pan_ai.tool` rows point at an
action the administrator exposed with a name, a description and a schema;
the runtime runs it as the run's user with the model's arguments in the
context as `pan_ai_args`. And the action type "Run AI agent": an automation
rule or a scheduled action starts a run with a prompt rendered from the
record. The run carries the rule's or the scheduled action's user, never
the superuser: a scheduled action set to run as OdooBot refuses.
"""

import logging

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import AccessError, UserError

from ..tools import commit

_logger = logging.getLogger(__name__)

# What the Action menu may start at once, like a Fill button (models/base.py).
BY_HAND_MAX = 50


class IrActionsServer(models.Model):
    _inherit = "ir.actions.server"

    state = fields.Selection(
        selection_add=[("pan_ai_run", "Run AI agent")], ondelete={"pan_ai_run": "cascade"}
    )
    pan_ai_agent_id = fields.Many2one(
        "pan_ai.agent",
        string="Agent",
        ondelete="restrict",
        domain="[('is_scanner', '=', False)]",
    )
    pan_ai_prompt = fields.Text(
        string="Prompt",
        help="Inline template: {{ object.name }}, {{ object.partner_id.email }}. Without a record, plain text.",
    )
    pan_ai_post = fields.Boolean(string="Post the answer on the record", default=True)
    pan_ai_activity = fields.Boolean(string="Create an activity with the answer")

    @api.constrains("state", "pan_ai_agent_id", "pan_ai_prompt")
    def _check_pan_ai(self):
        for action in self.filtered(lambda a: a.state == "pan_ai_run"):
            if not action.pan_ai_agent_id or not action.pan_ai_prompt:
                raise UserError(_("Run AI agent needs an agent and a prompt."))

    def _can_execute_action_on_records(self, records):
        # Odoo asks write access on the model for any server action. An AI run
        # reads the records and posts on them as the person who asked, so it
        # asks what it uses: AI Pro access and read on the records.
        self.ensure_one()
        if self.sudo().state != "pan_ai_run":
            return super()._can_execute_action_on_records(records)
        if not self.env.user.has_group("pan_ai_pro.group_user"):
            raise AccessError(_("You don't have enough access rights to run this action."))
        if records.ids:
            records.check_access("read")

    def _run_action_pan_ai_run_multi(self, eval_context=None):
        """One run per record, or one run without a record. A scheduled run
        (a cron) takes its first slice here, the rest on the worker crons. A
        triggered run (an automation in somebody's request, the Action menu)
        goes to the workers whole: the person's transaction is theirs."""

        self.ensure_one()
        if self.env.uid == SUPERUSER_ID:
            raise UserError(
                _(
                    "Run AI agent must run as a real user, not as OdooBot. Pick a user on the action."
                )
            )
        caller = self.env.user
        records = (
            eval_context.get("records") or eval_context.get("record") if eval_context else None
        )
        # A rule (base.automation) marks its context; a schedule has no
        # records. Anything else with records is the Action menu: the
        # person's doing, capped like a Fill button and bounded.
        context = self.env.context
        by_hand = bool(records) and not ("__action_done" in context or "domain_post" in context)
        if records is None and context.get("active_model") and context.get("active_ids"):
            by_hand = True
            records = self.env[context["active_model"]].browse(context["active_ids"])
        if by_hand and len(records) > BY_HAND_MAX:
            raise UserError(_("Run the agent on at most %s records at once.", BY_HAND_MAX))
        kind = "triggered" if records else "scheduled"
        targets = list(records) if records else [None]
        if not by_hand:
            # A rule must not fail somebody's save, nor a schedule its cron.
            # A refusal (no key, no plan, a closed agent) is the same for every
            # record and already shows in Settings > AI Pro: log it, run nothing.
            try:
                self.env["pan_ai.run"]._check_may_start(self.pan_ai_agent_id, caller, kind)
            except UserError as error:
                _logger.warning("[AI Pro] %s did not run: %s", self.name, error)
                return False
        Thread = self.env["pan_ai.thread"]
        for record in targets:
            prompt = self._pan_ai_render(record)
            thread = Thread.sudo().create(
                {
                    "name": (prompt[:60] + ("..." if len(prompt) > 60 else ""))
                    if prompt
                    else self.name,
                    "kind": kind,
                    "user_id": caller.id,
                    "agent_id": self.pan_ai_agent_id.id,
                    "res_model": record._name if record is not None else False,
                    "res_id": record.id if record is not None else 0,
                    "post_answer": self.pan_ai_post and record is not None,
                    "activity": self.pan_ai_activity and record is not None,
                }
            )
            run = self.env["pan_ai.run"].start(
                thread, prompt, kind=kind, caller=caller, by_hand=by_hand
            )
            inline = self.env.context.get("pan_ai_inline")
            if kind == "triggered" and not inline:
                run._wake_worker()
                continue
            commit(self.env)
            run._run_now("inline" if inline else "cron")
        return False

    def _pan_ai_render(self, record):
        template = self.pan_ai_prompt or ""
        if record is None or "{{" not in template:
            return template
        rendered = self.env["mail.render.mixin"]._render_template(
            template, record._name, record.ids, engine="inline_template"
        )
        return rendered.get(record.id, template)
