# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""An applicant's contact details and skills from their CV
(docs/plans/scanning.md). What is written on it, and nothing about the
person: no score, no summary, no guess at a level.
"""

import re
from datetime import timedelta
from urllib.parse import urlsplit

from pydantic import Field

from odoo import _, api, models
from odoo.addons.pan_ai_pro.runtime.scan_types import Document, text, texts
from odoo.fields import Command
from odoo.tools import email_normalize, parse_contact_from_email

# Skill names sent along so the answer uses this company's words.
MAX_SKILLS = 500


class Cv(Document):
    is_cv: bool = Field(True, description="A CV, resume or application letter")
    name: text(120) = Field("", description="The applicant's full name")
    email: text(128) = ""
    phone: text(32) = Field("", description="Mobile when there is more than one")
    linkedin: text(250) = Field("", description="LinkedIn profile address")
    skills: texts(60, 80) = Field(
        default=[], description="Skills and languages the CV names; a listed one exactly as listed"
    )


def linkedin_url(value):
    """A profile on linkedin.com, or nothing: this becomes a link people click."""
    try:
        parts = urlsplit(value if "://" in value else f"https://{value}")
    except ValueError:
        return ""
    host = (parts.hostname or "").lower() if parts.scheme in ("http", "https") else ""
    path = parts.path.rstrip("/")
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        return ""
    return f"https://www.linkedin.com{path}" if re.fullmatch(r"/(in|pub)/[\w%./-]+", path) else ""


def phone_number(value):
    return value if sum(c.isdigit() for c in value) >= 6 else ""


class HrApplicant(models.Model):
    _name = "hr.applicant"
    _inherit = ["hr.applicant", "pan_ai.scan.mixin"]

    _pan_ai_scan_setting = "pan_ai_scan_cvs"
    _pan_ai_scan_word = True

    def _pan_ai_scan_open(self):
        return self.active and self.application_status == "ongoing"

    def _pan_ai_scan_title(self):
        return _("Applicant %s", self.id)

    def _pan_ai_scan_schema(self):
        return Cv

    def _pan_ai_scan_prompt(self):
        prompt = (
            "The document is the CV of somebody who applies for a job. Return contact details "
            "and skill names only. Do not judge, rank or describe the person."
        )
        if "applicant_skill_ids" in self._fields:
            skills = self.env["hr.skill"].search([], limit=MAX_SKILLS).mapped("name")
            if skills:
                prompt += "\nThe skills this company uses:\n" + "\n".join(
                    f"- {name}" for name in dict.fromkeys(skills)
                )
        else:
            prompt += " Leave skills empty."
        return prompt

    # ---- it came in ----------------------------------------------------------

    def _message_set_main_attachment_id(self, *args, **kwargs):
        """A mail and a file in the chatter end here."""
        before = self.message_main_attachment_id
        result = super()._message_set_main_attachment_id(*args, **kwargs)
        if self.message_main_attachment_id != before:
            self._pan_ai_scan_auto()
        return result

    def _message_log(self, *, attachment_ids=False, **kwargs):
        """The website's form logs its files and sets no main attachment."""
        message = super()._message_log(attachment_ids=attachment_ids, **kwargs)
        if attachment_ids:
            self._pan_ai_scan_auto()
        return message

    # ---- filling --------------------------------------------------------------

    def _pan_ai_scan_fill(self, output):
        """Returns only what found no place: a CV is personal, so what is on
        the applicant is not kept twice."""
        cv = output
        kept = {"is_cv": cv.is_cv, "uncertain": cv.uncertain}
        if not cv.is_cv:
            return kept
        self._pan_ai_scan_forwarded(cv)
        values = {}
        if cv.name and not self.partner_name:
            values["partner_name"] = cv.name
        if not self.linkedin_profile and (url := linkedin_url(cv.linkedin)):
            values["linkedin_profile"] = url
        kept |= self._pan_ai_scan_contact(cv, values)
        self.write(values)
        if "applicant_skill_ids" in self._fields:
            kept["unknown_skills"] = self._pan_ai_scan_skills(cv.skills)
        return kept

    def _pan_ai_scan_forwarded(self, cv):
        """A colleague forwarded the mail and Odoo took them for the applicant:
        what came from their mail makes room. What a person typed stays, and
        so does a colleague who applies for the job."""
        colleague = self.partner_id.sudo()
        if not colleague.user_ids.filtered(lambda user: not user.share):
            return
        mail = (
            self.sudo()
            .message_ids.filtered(lambda m: m.message_type == "email" and m.author_id == colleague)
            .sorted("id")[:1]
        )
        sender, address = parse_contact_from_email(mail.email_from or "")
        names = {name.casefold() for name in (sender, colleague.name) if name}
        own = cv.email and email_normalize(cv.email) in (address, colleague.email_normalized)
        if not mail or not cv.name or own or cv.name.casefold() in names:
            return
        values = {}
        if (self.partner_name or "").casefold() in names:
            values["partner_name"] = False
        if email_normalize(self.email_from or "") in (address, colleague.email_normalized):
            values["email_from"] = False
        if self.partner_phone == colleague.phone:
            values["partner_phone"] = False
        # First loose from the colleague: Odoo writes these on the contact.
        self.write({"partner_id": False})
        self.write(values)

    def _pan_ai_scan_contact(self, cv, values):
        """Mail and phone. Odoo joins an applicant to the contact with that
        address and writes name and phone on to it, so a contact that was here
        before this applicant is not touched: anybody can put the address of a
        customer on a CV. Somebody who applies again has the same name."""
        left = {}
        name = self.partner_name or values.get("partner_name") or ""
        contact = self.partner_id
        new = not contact or contact.create_date >= self.create_date - timedelta(minutes=5)
        mail = email_normalize(cv.email) or ""
        if mail and not self.email_from:
            known = self.env["res.partner"].sudo().search([("email_normalized", "=", mail)])
            same = all((partner.name or "").casefold() == name.casefold() for partner in known)
            if name and new and same:
                values["email_from"] = mail
                new = not known
            else:
                left["email"] = mail
        phone = phone_number(cv.phone)
        if phone and not self.partner_phone:
            if new:
                values["partner_phone"] = phone
            else:
                left["phone"] = phone
        return left

    def _pan_ai_scan_skills(self, names):
        """Skills this company has, by exact name, on the default level of
        their type; the names it does not have are returned."""
        Skill = self.env["hr.skill"]
        by_name = {}
        for skill in Skill.search([("name", "in", names)]) | Skill.search([], limit=5000):
            by_name.setdefault(skill.name.casefold(), skill)
        unknown, commands = [], []
        have = self.applicant_skill_ids.skill_id
        for name in names:
            skill = by_name.get(name.casefold())
            levels = skill.skill_type_id.skill_level_ids if skill else None
            if not levels:
                unknown.append(name)
            elif skill not in have:
                have |= skill
                level = levels.filtered("default_level")[:1] or levels[:1]
                commands.append(
                    Command.create(
                        {
                            "skill_id": skill.id,
                            "skill_type_id": skill.skill_type_id.id,
                            "skill_level_id": level.id,
                        }
                    )
                )
        if commands:
            self.write({"applicant_skill_ids": commands})
        return unknown

    # ---- what to look at -------------------------------------------------------

    @api.depends("partner_name", "email_from", "partner_phone", "application_status")
    def _compute_pan_ai_scan_points(self):
        super()._compute_pan_ai_scan_points()

    def _pan_ai_scan_check(self, data):
        if not data["is_cv"]:
            return [_("This is not a CV.")]
        points = []
        if data.get("email") and not self.email_from:
            points.append(_("Email on the CV: %s", data["email"]))
        if data.get("phone") and data["phone"] != self.partner_phone:
            points.append(_("Phone on the CV: %s", data["phone"]))
        if not self.partner_name:
            points.append(_("No name found."))
        if data.get("unknown_skills"):
            points.append(_("Skills not in Odoo: %s", ", ".join(data["unknown_skills"])))
        labels = {
            "name": "partner_name",
            "email": "email_from",
            "phone": "partner_phone",
            "linkedin": "linkedin_profile",
        }
        return points + self._pan_ai_scan_uncertain(data, labels)
