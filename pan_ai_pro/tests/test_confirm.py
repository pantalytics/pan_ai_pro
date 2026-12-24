# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""The value the approval page's button brings back (`confirm`): kept when its
hash is the one the start was answered with, shown on the next poll."""

import hashlib
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.service.model import get_public_method
from odoo.tests import HttpCase, tagged

from ..controllers.main import RETURN_PATH
from ..models.platform import LINK_PREFIX

START = LINK_PREFIX + "/start"
POLL = LINK_PREFIX + "/poll"
VALUE = "value-of-the-test"


@tagged("post_install", "-at_install")
class TestConfirm(HttpCase):
    def setUp(self):
        super().setUp()
        self.Link = self.env["pan_ai.license"]
        self.Link.sudo().search([]).unlink()
        self.calls = []
        self.answers = {POLL: (200, {"status": "pending"})}

        def post(_link, path, payload, key=None):
            self.calls.append((path, payload))
            return self.answers.get(path, (503, {}))

        patcher = patch.object(type(self.Link), "_post", post)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _start(self, **extra):
        self.answers[START] = (
            200,
            {
                "status": "started",
                "user_code": "KHQH-NG34",
                "device_token": "dev",
                "verify_url": "https://platform.test/link",
                "expires_at": "2099-01-01T00:00:00+00:00",
                **extra,
            },
        )
        self.Link.action_connect()
        return self.Link.current()

    def _with_confirm(self):
        return self._start(confirm_sha256=hashlib.sha256(VALUE.encode()).hexdigest())

    def _polled(self):
        self.Link.current().action_check_approval()
        return next(body for path, body in reversed(self.calls) if path == POLL)

    def test_connect_asks_for_it(self):
        self._with_confirm()
        sent = next(body for path, body in self.calls if path == START)
        self.assertIs(sent.get("confirm"), True)

    def test_the_poll_shows_what_came_back(self):
        self._with_confirm()
        self.assertEqual(self._polled(), {"device_token": "dev"})
        self.Link.take_confirm(VALUE)
        self.assertEqual(self._polled(), {"device_token": "dev", "confirm": VALUE})

    def test_another_value_is_not_kept(self):
        link = self._with_confirm()
        for value in ("other", "", None, 7):
            self.Link.take_confirm(value)
            self.assertFalse(link.confirm)

    def test_it_goes_with_the_pairing(self):
        link = self._with_confirm()
        self.Link.take_confirm(VALUE)
        self.answers[POLL] = (200, {"status": "linked", "key": "mp_test"})
        link.action_check_approval()
        self.assertEqual(link.status, "active")
        self.assertFalse(link.confirm or link.confirm_hash)
        self.Link.take_confirm(VALUE)
        self.assertFalse(link.confirm)

    def test_a_new_start_forgets_the_last_one(self):
        link = self._with_confirm()
        self.Link.take_confirm(VALUE)
        self._start()
        self.assertFalse(link.confirm or link.confirm_hash)

    def test_a_platform_without_it(self):
        link = self._start()
        self.Link.take_confirm(VALUE)
        self.assertFalse(link.confirm)
        self.assertEqual(self._polled(), {"device_token": "dev"})

    def test_it_is_not_a_method_for_rpc(self):
        with self.assertRaises(AccessError):
            get_public_method(self.Link, "take_confirm")

    def test_the_way_back_keeps_it_and_asks_to_sign_in(self):
        link = self._with_confirm()
        self.authenticate(None, None)
        answer = self.url_open(f"{RETURN_PATH}?confirm=other", allow_redirects=False)
        self.assertIn("/web/login", answer.headers["Location"])
        link.invalidate_recordset()
        self.assertFalse(link.confirm)
        answer = self.url_open(f"{RETURN_PATH}?confirm={VALUE}", allow_redirects=False)
        self.assertIn("/web/login", answer.headers["Location"])
        self.assertIn("pantalytics/return", answer.headers["Location"])
        self.assertNotIn(VALUE, answer.headers["Location"])
        link.invalidate_recordset()
        self.assertEqual(link.confirm, VALUE)
        self.assertEqual(link.status, "pending")

    def test_the_way_back_of_an_administrator_collects_the_key(self):
        link = self._with_confirm()
        self.answers[POLL] = (200, {"status": "linked", "key": "mp_test"})
        self.authenticate("admin", "admin")
        answer = self.url_open(f"{RETURN_PATH}?confirm={VALUE}", allow_redirects=False)
        self.assertIn("/odoo/settings", answer.headers["Location"])
        self.assertIn((POLL, {"device_token": "dev", "confirm": VALUE}), self.calls)
        link.invalidate_recordset()
        self.assertEqual(link.status, "active")
