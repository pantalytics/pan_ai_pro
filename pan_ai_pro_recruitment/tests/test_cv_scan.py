# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""A CV from file to applicant: what is written, nothing about the person."""

import base64
import io
import json
import zipfile

from odoo.addons.pan_ai_pro.runtime.document import DOCX
from odoo.addons.pan_ai_pro.tests.scan_common import ScanTools, pdf_bytes
from odoo.tests import TransactionCase, new_test_user, tagged

from ..models.hr_applicant import linkedin_url

CV = {
    "is_cv": True,
    "name": "Robin Voorbeeld",
    "email": "Robin@Example.com",
    "phone": "+31 6 12345678",
    "linkedin": "linkedin.com/in/robin-voorbeeld",
    "skills": ["Scanning", "Juggling"],
}


@tagged("post_install", "-at_install")
class TestCvScan(ScanTools, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.recruiter = new_test_user(
            cls.env, "aiscan-recruiter", groups="hr_recruitment.group_hr_recruitment_user"
        )
        cls.job = cls.env["hr.job"].create({"name": "Welder"})
        cls.skills = "applicant_skill_ids" in cls.env["hr.applicant"]._fields
        if cls.skills:
            cls.type = cls.env["hr.skill.type"].create(
                {
                    "name": "Office",
                    "skill_ids": [(0, 0, {"name": "Scanning"}), (0, 0, {"name": "Typing"})],
                    "skill_level_ids": [
                        (0, 0, {"name": "Good", "level_progress": 80}),
                        (0, 0, {"name": "Some", "level_progress": 30, "default_level": True}),
                    ],
                }
            )

    def applicant(self, **values):
        applicant = self.env["hr.applicant"].create({"job_id": self.job.id, **values})
        self.attach(applicant)
        return applicant

    def scan(self, applicant=None, **changes):
        applicant = (applicant or self.applicant()).with_user(self.recruiter)
        applicant.action_pan_ai_scan()
        self.run = self.serve(applicant, {**CV, **changes})
        self.assertEqual(self.run.status, "ok", self.run.error)
        return applicant

    def test_a_cv_fills_the_applicant(self):
        applicant = self.scan()
        self.assertEqual(applicant.partner_name, "Robin Voorbeeld")
        self.assertEqual(applicant.email_from, "robin@example.com")
        self.assertEqual(applicant.partner_phone, "+31 6 12345678")
        self.assertEqual(applicant.linkedin_profile, "https://www.linkedin.com/in/robin-voorbeeld")
        if self.skills:
            skill = applicant.applicant_skill_ids
            self.assertEqual(skill.skill_id.name, "Scanning")
            self.assertEqual(skill.skill_level_id.name, "Some", "no level was read: the default")
            self.assertEqual(self.points(applicant), ["Skills not in Odoo: Juggling"])
            self.assertFalse(self.env["hr.skill"].search([("name", "=", "Juggling")]))

    def test_no_judgement(self):
        """Neither asked for nor taken."""
        before = {"priority": "0", "kanban_state": None}
        applicant = self.applicant()
        stage = applicant.stage_id
        self.scan(applicant, score=9, priority="3", summary="Great", stage_id=4)
        self.assertEqual((applicant.priority, applicant.stage_id), (before["priority"], stage))
        [request] = self.provider.requests
        schema = request["tools"][0]["function"]["parameters"]["properties"]
        self.assertEqual(
            set(schema), {"is_cv", "name", "email", "phone", "linkedin", "skills", "uncertain"}
        )
        self.assertIn("Do not judge, rank or describe the person", json.dumps(request))

    def test_personal_data_is_not_kept_twice(self):
        self.scan()
        kept = json.dumps(self.run.scan_data)
        for value in ("Robin", "example.com", "12345678"):
            self.assertNotIn(value, kept)
            self.assertNotIn(value, self.run.thread_id.name)

    def test_what_was_typed_stays(self):
        applicant = self.applicant(partner_name="R. Voorbeeld", partner_phone="010 1234567")
        self.scan(applicant)
        self.assertEqual(applicant.partner_name, "R. Voorbeeld")
        self.assertEqual(applicant.partner_phone, "010 1234567")

    def test_a_customers_address_on_a_cv(self):
        """Odoo joins an applicant to the contact with that address and writes
        the applicant's name and phone on it."""
        customer = self.env["res.partner"].create(
            {"name": "Big Customer", "email": "robin@example.com", "phone": "+31 20 0000000"}
        )
        applicant = self.scan()
        self.assertEqual((customer.name, customer.phone), ("Big Customer", "+31 20 0000000"))
        self.assertNotEqual(applicant.partner_id, customer)
        self.assertIn("Email on the CV: robin@example.com", self.points(applicant))

    def test_links_that_are_not_linkedin(self):
        for value in (
            "javascript:alert(1)",
            "https://linkedin.com.evil.example/in/x",
            "https://evil.example/linkedin.com/in/x",
            "https://user@evil.example/in/x",
            "https://www.linkedin.com/redirect?url=https://evil.example",
            "https://[broken",
            "",
        ):
            with self.subTest(value=value):
                self.assertEqual(linkedin_url(value), "")
        for value in ("www.linkedin.com/in/a-b/", "https://nl.linkedin.com/in/a-b?x=1"):
            self.assertEqual(linkedin_url(value), "https://www.linkedin.com/in/a-b")

    def test_values_that_do_not_fit(self):
        applicant = self.scan(
            name="x" * 900, email="a@b, c@d", phone="call me", linkedin="//", skills="all"
        )
        self.assertEqual(len(applicant.partner_name), 120)
        self.assertFalse(applicant.email_from or applicant.partner_phone)
        self.assertFalse(applicant.linkedin_profile)

    def test_not_a_cv(self):
        applicant = self.scan(is_cv=False)
        self.assertFalse(applicant.partner_name)
        self.assertEqual(self.points(applicant), ["This is not a CV."])

    def test_a_word_file(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr(
                "word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/'
                'main"><w:body><w:p><w:r><w:t>Robin from Word</w:t></w:r></w:p></w:body>'
                "</w:document>",
            )
        applicant = self.env["hr.applicant"].create({"job_id": self.job.id})
        self.attach(applicant, out.getvalue(), "cv.docx", DOCX)
        self.scan(applicant)
        self.assertIn("Robin from Word", json.dumps(self.provider.requests))

    def test_a_mailed_cv(self):
        self.company.pan_ai_scan_cvs = "auto"
        self.company.pan_ai_scan_user_id = self.recruiter
        content = base64.b64encode(pdf_bytes()).decode()
        applicant = self.env["hr.applicant"].browse(
            self.env["mail.thread"]
            .sudo()
            .message_process(
                "hr.applicant",
                "From: Robin V <robin@example.com>\r\nTo: jobs@example.com\r\nSubject: job\r\n"
                "Message-ID: <cv-1@example.com>\r\nMIME-Version: 1.0\r\n"
                'Content-Type: multipart/mixed; boundary="b"\r\n\r\n--b\r\n'
                "Content-Type: text/plain\r\n\r\nSee attached\r\n--b\r\n"
                'Content-Type: application/pdf; name="cv.pdf"\r\n'
                'Content-Disposition: attachment; filename="cv.pdf"\r\n'
                f"Content-Transfer-Encoding: base64\r\n\r\n{content}\r\n--b--\r\n",
            )
        )
        run = self.serve(applicant, CV)
        self.assertEqual((run.status, run.user_id), ("ok", self.recruiter), run.error)
        self.assertIn("robin@example.com", applicant.email_from)
        self.assertEqual(applicant.partner_phone, "+31 6 12345678")

    def test_refused_applicants_are_not_scanned(self):
        applicant = self.applicant(partner_name="R")
        applicant.active = False
        self.assertFalse(applicant.pan_ai_can_scan)
