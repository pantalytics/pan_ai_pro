# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""Pick an agent on an activity and it does the to-do for the person it is
assigned to, in their AI chat with it; no Odoo user per agent
(docs/plans/ai-colleague.md, section 3)."""

from ..compat import params
from .common import AiProCase

WRITE_PHONE = "write_record"


class ActivityCase(AiProCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user.group_ids = [(4, cls.env.ref("base.group_partner_manager").id)]
        cls.acme = cls.env["res.partner"].create({"name": "Acme", "phone": "111"})

    def todo(self, summary="Call back", creator=None, **values):
        return (
            self.env["mail.activity"]
            .with_user(creator or self.user)
            .create(
                {
                    "res_model_id": self.env["ir.model"]._get_id("res.partner"),
                    "res_id": self.acme.id,
                    "user_id": self.user.id,
                    "summary": summary,
                    "activity_type_id": self.env.ref("mail.mail_activity_data_todo").id,
                    "pan_ai_agent_id": self.agent.id,
                    **values,
                }
            )
        )

    def pick_up(self):
        self.env["mail.activity"]._cron_pan_ai_activities()

    def notes_by_agent(self):
        return self.acme.message_ids.filtered(lambda m: m.author_id == self.agent.partner_id)

    def is_open(self, activity):
        return bool(activity.exists() and activity.active)

    def write_phone(self):
        return [
            (WRITE_PHONE, {"model": "res.partner", "id": self.acme.id, "values": {"phone": "222"}})
        ]

    def seen(self, run):
        """Everything the run read: the conversation, tool returns included."""
        return run.thread_id.sudo().conversation or ""


class TestActivity(ActivityCase):
    def test_the_agent_does_the_todo_in_the_persons_chat_and_marks_it_done(self):
        self.fake(["Called Acme, they want a quote."])
        activity = self.todo()
        self.pick_up()
        run = activity.pan_ai_run_id
        self.assertEqual((run.caller_id, run.user_id), (self.user, self.user), "their rights")
        chat = run.thread_id.channel_id
        self.assertEqual(chat.channel_type, "ai", "the person's own chat with the agent")
        self.assertIn("To-do: Call back, on Acme", " ".join(chat.sudo().message_ids.mapped("body")))
        self.assertIn('Record: Contact "Acme"', run.prompt)
        run._run_now("cron")
        self.assertEqual(run.status, "ok")
        self.assertFalse(self.is_open(activity), "done means the activity is marked done")
        self.assertIn("they want a quote", " ".join(self.notes_by_agent().mapped("body")))

    def test_no_agent_no_work(self):
        self.fake(["never"])
        activity = self.todo(pan_ai_agent_id=False)
        self.pick_up()
        self.assertFalse(activity.pan_ai_run_id)

    def test_one_todo_at_a_time_per_chat(self):
        self.fake(["first done"])
        first = self.todo("First")
        second = self.todo("Second")
        self.pick_up()
        self.assertTrue(first.pan_ai_run_id)
        self.assertFalse(second.pan_ai_run_id, "the second waits for the first")
        first.pan_ai_run_id._run_now("cron")
        self.fake(["second done"])
        self.pick_up()
        self.assertTrue(second.pan_ai_run_id)

    def test_a_todo_an_automation_made_waits_for_its_person(self):
        self.fake([self.write_phone(), "Phone updated."])
        activity = self.todo("Fix the phone", creator=self.env.ref("base.user_root"))
        self.pick_up()
        run = activity.pan_ai_run_id
        self.assertEqual(run.caller_id, self.user, "the person the to-do is assigned to decides")
        run._run_now("cron")
        self.assertEqual(run.status, "interrupted")
        self.assertTrue(self.is_open(activity))
        chat = run.thread_id.channel_id.with_user(self.user)
        call = chat.pan_ai_state()["pending"][0]
        self.assertIn('Change Contact "Acme"', call["effect"])
        chat.pan_ai_decide(run.id, {call["id"]: True})
        self.assertEqual(self.acme.phone, "222")
        self.assertFalse(self.is_open(activity))
        self.assertIn("Changes allowed by Sam", " ".join(self.notes_by_agent().mapped("body")))

    def test_an_approval_nobody_decides_on_stops_after_a_day(self):
        self.fake([self.write_phone(), "never"])
        activity = self.todo("Fix the phone")
        self.pick_up()
        run = activity.pan_ai_run_id
        run._run_now("cron")
        self.env.cr.execute(
            "UPDATE pan_ai_run SET write_date = now() - interval '25 hours' WHERE id = %s",
            [run.id],
        )
        run.invalidate_recordset(["write_date"])
        self.env["pan_ai.run"]._cron_expire_approvals()
        self.assertEqual(run.status, "cancelled")
        self.assertEqual(self.acme.phone, "111")
        self.assertTrue(self.is_open(activity), "a to-do that was not done stays open")

    def test_a_person_who_may_not_use_the_agent_gets_nothing_done(self):
        self.agent.group_ids = [(6, 0, [self.env.ref("base.group_system").id])]
        activity = self.todo()
        self.pick_up()
        self.assertFalse(activity.pan_ai_run_id)
        self.assertFalse(activity.pan_ai_agent_id)

    def test_odoos_schedule_dialog_hands_the_agent_to_the_todo(self):
        self.fake(["Counted."])
        wizard = (
            self.env["mail.activity.schedule"]
            .with_user(self.user)
            .with_context(active_model="res.partner", active_ids=self.acme.ids)
            .create(
                {
                    "activity_type_id": self.env.ref("mail.mail_activity_data_todo").id,
                    "summary": "Count our contacts",
                    "activity_user_id": self.user.id,
                    "pan_ai_agent_id": self.agent.id,
                }
            )
        )
        wizard.action_schedule_activities()
        activity = self.env["mail.activity"].search([("summary", "=", "Count our contacts")])
        self.assertEqual(activity.pan_ai_agent_id, self.agent)
        self.pick_up()
        self.assertTrue(activity.pan_ai_run_id)


UUID_QUERY = [
    (
        "search_records",
        {
            "model": "ir.config_parameter",
            "domain": [["key", "=", "database.uuid"]],
            "fields": ["value"],
        },
    )
]


class TestActivityGivenBySomeoneElse(ActivityCase):
    """A to-do somebody gives a colleague runs with the colleague's rights,
    so nothing runs as them before they allow it: every call, reads too,
    waits for their Allow (docs/plans/ai-colleague.md, section 3, decision 2)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ada = cls.env["res.users"].create(
            {
                "name": "Ada",
                "login": "ada",
                "group_ids": [
                    (6, 0, [cls.env.ref("base.group_system").id]),
                    (4, cls.env.ref("base.group_partner_manager").id),
                ],
            }
        )
        cls.uuid = params(cls.env).get_str("database.uuid")

    def test_a_todo_given_to_a_colleague_reads_nothing_before_their_allow(self):
        self.fake([UUID_QUERY, "Found it."])
        activity = self.todo("Look up the database", user_id=self.ada.id)
        self.pick_up()
        run = activity.pan_ai_run_id
        self.assertEqual(run.user_id, self.ada, "the colleague's rights")
        run._run_now("cron")
        self.assertEqual(run.status, "interrupted", "the read waits for the colleague")
        self.assertNotIn(self.uuid, self.seen(run))
        self.assertNotIn(self.uuid, " ".join(self.acme.message_ids.mapped("body")))
        self.assertTrue(self.is_open(activity))
        chat = run.thread_id.channel_id.with_user(self.ada)
        self.assertIn("from Sam", " ".join(chat.sudo().message_ids.mapped("body")))
        call = chat.pan_ai_state()["pending"][0]
        self.assertEqual(call["name"], "search_records")
        chat.pan_ai_decide(run.id, {call["id"]: False})
        self.assertNotIn(self.uuid, self.seen(run))

    def test_the_colleague_may_allow_the_read(self):
        self.fake([UUID_QUERY, "Found it."])
        activity = self.todo("Look up the database", user_id=self.ada.id)
        self.pick_up()
        run = activity.pan_ai_run_id
        run._run_now("cron")
        chat = run.thread_id.channel_id.with_user(self.ada)
        call = chat.pan_ai_state()["pending"][0]
        chat.pan_ai_decide(run.id, {call["id"]: True})
        self.assertEqual(run.status, "ok")
        self.assertIn(self.uuid, self.seen(run))
        self.assertFalse(self.is_open(activity))

    def test_handing_a_todo_over_counts_as_giving_it(self):
        self.fake([UUID_QUERY, "Found it."])
        mine = self.todo("Look up the database", creator=self.ada, user_id=self.ada.id)
        mine.with_user(self.user).write({"summary": "Look up the database secret"})
        self.pick_up()
        mine.pan_ai_run_id._run_now("cron")
        self.assertEqual(mine.pan_ai_run_id.status, "interrupted")

    def test_the_giver_cannot_be_written(self):
        activity = self.todo("Look up the database", user_id=self.ada.id)
        activity.with_user(self.user).write({"pan_ai_given_by_id": self.ada.id})
        self.assertEqual(activity.pan_ai_given_by_id, self.user)

    def test_a_todo_people_give_themselves_reads_without_asking(self):
        self.fake([UUID_QUERY, "Found it."])
        activity = self.todo("Look up the database", creator=self.ada, user_id=self.ada.id)
        self.pick_up()
        run = activity.pan_ai_run_id
        run._run_now("cron")
        self.assertEqual(run.status, "ok")
        self.assertIn(self.uuid, self.seen(run))


class TestTheRunBehindATodo(ActivityCase):
    """A run's answer lands on the record of the to-do it is linked to, so
    only the queue makes that link: no client, and no caller's context."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ada = cls.env["res.users"].create(
            {
                "name": "Ada",
                "login": "ada",
                "group_ids": [
                    (4, cls.env.ref("base.group_user").id),
                    (4, cls.env.ref("base.group_partner_manager").id),
                ],
            }
        )

    def adas_run(self):
        """A run in Ada's own chat, waiting for her Allow."""
        self.fake([self.write_phone(), "Ada's own answer."])
        _channel, thread = self.chat(user=self.ada)
        run = thread.live_run_id
        self.assertEqual(run.status, "interrupted")
        return run

    def allow(self, run):
        chat = run.thread_id.channel_id.with_user(self.ada)
        chat.pan_ai_decide(run.id, {c["id"]: True for c in chat.pan_ai_state()["pending"]})
        self.assertEqual(run.status, "ok")

    def test_nobody_creates_a_todo_with_a_run(self):
        run = self.adas_run()
        Activity = self.env["mail.activity"]
        default = {"default_pan_ai_run_id": run.id}
        self.assertFalse(self.todo(pan_ai_run_id=run.id).pan_ai_run_id, "in the values")
        plain = self.todo()
        values = {
            "res_model_id": plain.res_model_id.id,
            "res_id": self.acme.id,
            "user_id": self.user.id,
        }
        for model in (Activity.with_user(self.user), Activity.sudo()):
            self.assertFalse(model.with_context(**default).create(values).pan_ai_run_id)
        copy = plain.with_user(self.user).copy({"pan_ai_run_id": run.id})
        self.assertFalse(copy.pan_ai_run_id, "a copy")

    def test_nobody_writes_the_run_of_a_todo(self):
        run = self.adas_run()
        activity = self.todo()
        activity.with_user(self.user).write({"pan_ai_run_id": run.id})
        self.assertFalse(activity.pan_ai_run_id)
        # nor together with a field that says what the to-do is, nor under sudo
        activity.with_user(self.user).write({"summary": "New", "pan_ai_run_id": run.id})
        activity.sudo().write({"pan_ai_run_id": run.id})
        self.assertFalse(activity.pan_ai_run_id)
        self.assertEqual((activity.summary, activity.pan_ai_given_by_id), ("New", self.user))
        # nor taken off one that is being worked on, which would start it twice
        self.fake(["Done."])
        self.pick_up()
        own = activity.pan_ai_run_id
        self.assertTrue(own)
        activity.with_user(self.user).write({"pan_ai_run_id": False})
        self.assertEqual(activity.pan_ai_run_id, own)

    def test_another_persons_answer_stays_off_the_record(self):
        run = self.adas_run()
        activity = self.todo()
        activity.with_user(self.user).write({"pan_ai_run_id": run.id})
        self.allow(run)
        self.assertNotIn("Ada's own answer", " ".join(self.acme.message_ids.mapped("body")))
        self.assertTrue(self.is_open(activity))

    def test_a_link_that_is_there_already_posts_nothing(self):
        """A row from before the link was closed: the run was not started for
        this to-do, and not for its person."""
        run = self.adas_run()
        sams, adas = self.todo(), self.todo(user_id=self.ada.id)
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE mail_activity SET pan_ai_run_id = %s WHERE id IN %s",
            [run.id, tuple((sams | adas).ids)],
        )
        self.env.invalidate_all()
        self.allow(run)
        self.assertNotIn("Ada's own answer", " ".join(self.acme.message_ids.mapped("body")))
        self.assertTrue(self.is_open(sams) and self.is_open(adas))

    def test_a_new_agent_or_person_still_starts_the_todo_over(self):
        self.fake(["Done."])
        activity = self.todo()
        self.pick_up()
        self.assertTrue(activity.pan_ai_run_id)
        activity.with_user(self.user).write({"user_id": self.ada.id})
        self.assertFalse(activity.pan_ai_run_id)
        self.assertEqual(activity.pan_ai_given_by_id, self.user)
