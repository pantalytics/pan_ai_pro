# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""A CV from file to applicant: what is written, nothing about the person."""

import io
import json
import zipfile

from odoo.addons.pan_ai_pro.runtime.document import DOCX
from odoo.addons.pan_ai_pro.tests.scan_common import ScanTools, pdf_bytes
from odoo.exceptions import AccessError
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

    def test_somebody_who_applies_again(self):
        first = self.scan()
        contact = first.partner_id
        self.assertTrue(contact)
        second = self.scan(phone="+31 6 99999999")
        self.assertEqual(second.email_from, "robin@example.com")
        self.assertEqual(second.partner_id, contact)
        self.assertEqual(contact.phone, "+31 6 12345678")
        self.assertIn("Phone on the CV: +31 6 99999999", self.points(second))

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
        applicant = self.mail_in("hr.applicant", "Robin V <robin@example.com>")
        run = self.serve(applicant, CV)
        self.assertEqual((run.status, run.user_id), ("ok", self.recruiter), run.error)
        self.assertIn("robin@example.com", applicant.email_from)
        self.assertEqual(applicant.partner_phone, "+31 6 12345678")

    def test_who_sees_what_a_cv_said(self):
        """An interviewer sees the applicants they were given, nobody else's,
        and never the recruiter's runs."""
        given = self.scan()
        other = self.applicant(email_from="typed@example.com", partner_name="Somebody Else")
        self.scan(other)
        interviewer = new_test_user(self.env, "aiscan-interviewer", groups="base.group_user")
        given.sudo().interviewer_ids = interviewer
        self.assertTrue(given.with_user(interviewer).pan_ai_scan_state)
        for name in ("pan_ai_scan_points", "partner_name"):
            with self.assertRaises(AccessError):
                other.with_user(interviewer).read([name])
        with self.assertRaises(AccessError):
            other.with_user(interviewer).action_pan_ai_scan()
        with self.assertRaises(AccessError):
            self.run.with_user(interviewer).read(["error"])

    def test_a_cv_from_the_website(self):
        """What website's form does: a visitor's applicant, then the file, then
        a note with the file on it. No main attachment."""
        self.company.pan_ai_scan_cvs = "auto"
        self.company.pan_ai_scan_user_id = self.recruiter
        visitor = self.env["hr.applicant"].with_user(self.env.ref("base.public_user")).sudo()
        applicant = visitor.create({"partner_name": "Robin Voorbeeld", "job_id": self.job.id})
        file = visitor.env["ir.attachment"].create(
            {
                "name": "cv.pdf",
                "raw": pdf_bytes(),
                "res_model": "hr.applicant",
                "res_id": applicant.id,
            }
        )
        applicant._message_log(
            attachment_ids=[(6, 0, file.ids)], body="Attached files", message_type="comment"
        )
        self.assertFalse(applicant.message_main_attachment_id)
        applicant = applicant.with_user(self.recruiter).sudo(False)
        self.serve(applicant, CV)
        self.assertEqual(applicant.linkedin_profile, "https://www.linkedin.com/in/robin-voorbeeld")

    def forwarded(self):
        """A mail from a colleague, with somebody's CV."""
        self.company.pan_ai_scan_cvs = "auto"
        self.company.pan_ai_scan_user_id = self.recruiter
        self.recruiter.partner_id.write(
            {"name": "Kim Colleague", "email": "kim@example.com", "phone": "+31 20 1111111"}
        )
        applicant = self.mail_in("hr.applicant", "Kim Colleague <kim@example.com>")
        self.assertEqual(applicant.partner_id, self.recruiter.partner_id)
        return applicant

    def test_a_cv_that_a_colleague_forwarded(self):
        applicant = self.forwarded()
        self.serve(applicant, CV)
        self.assertEqual(applicant.partner_name, "Robin Voorbeeld")
        self.assertEqual(applicant.email_from, "robin@example.com")
        self.assertEqual(applicant.partner_phone, "+31 6 12345678")
        self.assertEqual(self.recruiter.partner_id.name, "Kim Colleague")
        self.assertEqual(self.recruiter.email, "kim@example.com")

    def test_what_was_typed_on_a_forwarded_cv_stays(self):
        applicant = self.forwarded()
        applicant.partner_name = "R. Typed"
        self.serve(applicant, CV)
        self.assertEqual(applicant.partner_name, "R. Typed")

    def test_a_colleague_who_applies(self):
        applicant = self.forwarded()
        self.serve(applicant, {**CV, "name": "Kim Colleague", "email": "", "phone": ""})
        self.assertEqual(applicant.partner_id, self.recruiter.partner_id)
        self.assertEqual(applicant.email_from, "kim@example.com")

    def test_a_colleague_somebody_picked_stays(self):
        applicant = self.applicant(
            partner_name="Kim Colleague", partner_id=self.recruiter.partner_id.id
        )
        self.scan(applicant)
        self.assertEqual(applicant.partner_id, self.recruiter.partner_id)
        self.assertEqual(applicant.partner_name, "Kim Colleague")

    def test_a_deleted_applicant_leaves_nothing_to_read(self):
        self.env["res.partner"].create({"name": "Big Customer", "email": "robin@example.com"})
        applicant = self.scan()
        self.assertIn("robin@example.com", json.dumps(self.run.scan_data))
        applicant.sudo().unlink()
        self.assertFalse(self.run.scan_data)

    def test_refused_applicants_are_not_scanned(self):
        applicant = self.applicant(partner_name="R")
        applicant.active = False
        self.assertFalse(applicant.pan_ai_can_scan)
