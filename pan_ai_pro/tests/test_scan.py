# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""Scanning's own parts: the file on its way out, the answer on its way in,
and the Document scanner among the other agents. Whole scans are tested where
there is a record: pan_ai_pro_account, _expense and _recruitment.
"""

import io
import zipfile
from datetime import timedelta

from PIL import Image

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from ..runtime import document
from ..runtime.scan_types import clean, day, number, text, texts
from .scan_common import pdf_bytes

WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def docx(xml, name="word/document.xml"):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, xml)
    return out.getvalue()


@tagged("post_install", "-at_install")
class TestScanDocument(TransactionCase):
    def read(self, raw, **kwargs):
        file = self.env["ir.attachment"].create({"name": "x.pdf", "raw": raw})
        return document.read(file, **kwargs)

    def refused(self, raw, message, **kwargs):
        with self.assertRaisesRegex(UserError, message):
            self.read(raw, **kwargs)

    def test_a_pdf_goes_as_it_is(self):
        raw = pdf_bytes()
        content = self.read(raw)
        self.assertEqual((content.data, content.media_type), (raw, "application/pdf"))
        self.assertEqual(self.read(b"\r\n" + raw).media_type, "application/pdf")

    def test_a_photo_is_upright_smaller_and_says_not_where_it_was_taken(self):
        image = Image.new("RGB", (4000, 1000), "red")
        exif = Image.Exif()
        exif[0x0112] = 6  # turned a quarter
        exif[0x010E] = "at home"
        out = io.BytesIO()
        image.save(out, "JPEG", exif=exif)
        self.assertIn(b"at home", out.getvalue())
        content = self.read(out.getvalue())
        self.assertNotIn(b"at home", content.data)
        sent = Image.open(io.BytesIO(content.data))
        self.assertEqual((sent.width, sent.height), (550, 2200))
        self.assertFalse(sent.getexif())

    def test_a_transparent_image_gets_a_white_page(self):
        out = io.BytesIO()
        Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(out, "PNG")
        sent = Image.open(io.BytesIO(self.read(out.getvalue()).data))
        self.assertGreater(min(sent.getpixel((5, 5))), 250)

    def test_what_is_refused(self):
        self.refused(b"", "empty")
        self.refused(b"just text", "cannot be scanned")
        self.refused(b"%PDF-1.7 nothing", "damaged")
        self.refused(pdf_bytes(password="x"), "password")
        self.refused(b"\x89PNG\r\n\x1a\nrubbish", "damaged|cannot be scanned")
        self.refused(b"%PDF-" + b"0" * (document.MAX_BYTES + 1), "larger than 20 MB")

    def test_an_image_that_unpacks_to_too_much(self):
        self.patch(document, "MAX_PIXELS", 99)
        out = io.BytesIO()
        Image.new("RGB", (10, 10)).save(out, "PNG")
        self.refused(out.getvalue(), "too large")

    def test_word(self):
        body = f'<w:document xmlns:w="{WORD}"><w:p><w:r><w:t>One</w:t></w:r></w:p></w:document>'
        self.assertEqual(self.read(docx(body), word=True), "One")
        self.refused(docx(body), "cannot be scanned")
        self.refused(docx(body, "other.xml"), "cannot be scanned", word=True)
        bomb = '<!DOCTYPE x [<!ENTITY a "aaaa">]>' + body
        self.refused(docx(bomb), "damaged", word=True)
        self.refused(docx("<a/>"), "no text", word=True)
        self.refused(b"PK rubbish", "damaged", word=True)

    def test_a_word_file_that_unpacks_to_too_much(self):
        self.refused(docx("0" * (document.MAX_BYTES + 10)), "damaged", word=True)


@tagged("post_install", "-at_install")
class TestScanTypes(TransactionCase):
    def test_text(self):
        self.assertEqual(clean("a\x00\n\tb\u202ec\u200b", 10), "a b c".replace(" c", "c"))
        self.assertEqual(clean({"a": 1}, 10), "")
        self.assertEqual(clean(12, 1), "1")

    def test_number(self):
        for value in (None, True, "x", "nan", "inf", 1e13, [1]):
            self.assertIsNone(number(value), value)
        self.assertEqual(number("12.5"), 12.5)

    def test_day(self):
        for value in (None, "tomorrow", "2026-02-30", "1999-12-31", "9999-01-01", 5):
            self.assertIsNone(day(value), value)
        self.assertEqual(str(day("2026-02-03T10:00:00")), "2026-02-03")

    def test_lists_are_bounded(self):
        from pydantic import TypeAdapter

        some = TypeAdapter(texts(2, 3)).validate_python
        self.assertEqual(some(["abcdef", "abcxyz", "", 7, "z"]), ["abc", "7"])
        self.assertEqual(some("abc"), [])
        self.assertEqual(TypeAdapter(text(2)).validate_python(None), "")


@tagged("post_install", "-at_install")
class TestScannerAgent(TransactionCase):
    def setUp(self):
        super().setUp()
        self.scanner = self.env["pan_ai.agent"]._install_scanner()

    def test_there_is_one(self):
        self.assertEqual(self.env["pan_ai.agent"]._install_scanner(), self.scanner)
        self.assertEqual(self.env["pan_ai.agent"].search([("is_scanner", "=", True)]), self.scanner)
        self.assertEqual(self.scanner.status, "ready")

    def test_deleted_it_comes_back(self):
        self.env["pan_ai.run"].search([]).unlink()
        self.env["pan_ai.thread"].search([("agent_id", "=", self.scanner.id)]).unlink()
        self.scanner.unlink()
        self.assertTrue(self.env["pan_ai.agent"]._install_scanner().is_scanner)

    def test_it_is_not_somebody_to_chat_with(self):
        names = str(self.env["res.partner"].get_mention_suggestions("Document scanner"))
        self.assertNotIn(f"'id': {self.scanner.partner_id.id},", names)

    def test_old_scans_go(self):
        old = fields.Datetime.now() - timedelta(days=4000)
        thread = self.env["pan_ai.thread"].create(
            {"name": "x", "agent_id": self.scanner.id, "kind": "scan", "last_activity": old}
        )
        run = self.env["pan_ai.run"].create(
            {
                "thread_id": thread.id,
                "user_id": self.env.user.id,
                "kind": "scan",
                "status": "ok",
                "started_at": old,
                "scan_data": {"a": 1},
            }
        )
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE pan_ai_thread SET create_date = %s WHERE id = %s", [old, thread.id]
        )
        self.env.invalidate_all()
        self.env["pan_ai.thread"]._cron_retention()
        self.assertFalse(thread.exists() or run.exists())

    def test_uninstalled_kind_of_document(self):
        """A scan that waits while its module goes away ends, it does not
        stop the worker."""
        thread = self.env["pan_ai.thread"].create(
            {
                "name": "x",
                "agent_id": self.scanner.id,
                "kind": "scan",
                "res_model": "gone.model",
                "res_id": 1,
            }
        )
        run = self.env["pan_ai.run"].create(
            {"thread_id": thread.id, "kind": "scan", "user_id": self.env.user.id}
        )
        run._run_now("cron")
        self.assertEqual((run.status, run.error), ("failed", "The record was deleted."))
