# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""An attachment as something a model can read: the file itself for a PDF or
an image, text for a Word document.

The file comes from outside the company. It is recognised by its content,
never by its name, and bounded before anything opens it. Every refusal is a
`UserError` with the reason, for the record and the Activity list.
"""

import io
import zipfile
from xml.etree import ElementTree

from PIL import Image, ImageOps
from pydantic_ai import BinaryContent

from odoo.exceptions import UserError
from odoo.tools.mimetypes import guess_mimetype
from odoo.tools.pdf import PdfFileReader

MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 50
MAX_TEXT = 60000
# A page of small print stays readable at this size, and a phone's photo
# shrinks to a tenth of its bytes.
MAX_SIDE = 2200
MAX_PIXELS = 80_000_000
DOCX_PART = "word/document.xml"
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
# What an upload may be to count as scannable, before anyone opens it.
IMAGES = ("image/jpeg", "image/png", "image/webp", "image/gif", "image/bmp", "image/tiff")
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
SCANNABLE = ("application/pdf", *IMAGES)


def read(attachment, word=False):
    """What goes to the model for this attachment: `BinaryContent` or text."""
    env = attachment.env
    raw = bytes(attachment.raw or b"")
    if not raw:
        raise UserError(env._("The file is empty."))
    if len(raw) > MAX_BYTES:
        raise UserError(env._("The file is larger than %s MB.", MAX_BYTES // 1024 // 1024))
    # Some PDFs start with a few stray bytes; readers accept that.
    if b"%PDF-" in raw[:1024]:
        return _pdf(env, raw)
    if guess_mimetype(raw).startswith("image/"):
        return _image(env, raw)
    if word and raw[:2] == b"PK":
        return _word(env, raw)
    raise UserError(env._("This type of file cannot be scanned."))


def _pdf(env, raw):
    try:
        reader = PdfFileReader(io.BytesIO(raw), strict=False)
        # An empty password opens a PDF that only restricts printing.
        locked = reader.is_encrypted and not reader.decrypt("")
        pages = 0 if locked else _count(reader)
    except Exception as error:  # noqa: BLE001 - a broken file, whatever the parser calls it
        raise UserError(env._("The PDF is damaged.")) from error
    if locked:
        raise UserError(env._("The PDF has a password."))
    if not pages:
        raise UserError(env._("The PDF has no pages."))
    if pages > MAX_PAGES:
        raise UserError(env._("The PDF has more than %s pages.", MAX_PAGES))
    return BinaryContent(data=raw, media_type="application/pdf")


def _count(reader):
    """The number of pages, or one more than we accept. The page tree is the
    sender's: a small file can name the same branch again and again and grow
    to billions of pages, so the walk stops early."""
    todo, pages, seen = [reader.trailer["/Root"]["/Pages"]], 0, 0
    while todo and pages <= MAX_PAGES:
        node = todo.pop().get_object()
        seen += 1
        if seen > 20 * MAX_PAGES:
            raise ValueError("page tree")
        if "/Kids" in node:
            todo.extend(list(node["/Kids"].get_object())[: MAX_PAGES + 1])
        else:
            pages += 1
    return pages


def _image(env, raw):
    """Upright, no larger than needed, and without its metadata: a phone
    writes where the photo was taken into it."""
    try:
        image = Image.open(io.BytesIO(raw))
        if image.width * image.height > MAX_PIXELS:
            raise UserError(env._("The image is too large."))
        if image.format == "TIFF" and image.n_frames > 1:
            raise UserError(env._("The image has more than one page. Save it as a PDF."))
        image = ImageOps.exif_transpose(image)
        if image.mode in ("RGBA", "LA", "P"):
            image = image.convert("RGBA")
            page = Image.new("RGB", image.size, "white")
            page.paste(image, mask=image.getchannel("A"))
            image = page
        image = image.convert("RGB")
        image.thumbnail((MAX_SIDE, MAX_SIDE))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=88)
    except UserError:
        raise
    except Exception as error:  # noqa: BLE001 - a broken file, whatever the parser calls it
        raise UserError(env._("The image is damaged.")) from error
    return BinaryContent(data=out.getvalue(), media_type="image/jpeg")


def _word(env, raw):
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if DOCX_PART not in archive.namelist():
                raise UserError(env._("This type of file cannot be scanned."))
            with archive.open(DOCX_PART) as part:
                # Read with a ceiling: the size in the archive's list is a claim.
                xml = part.read(MAX_BYTES + 1)
        # Word writes no DOCTYPE; without one there are no entities to expand.
        if len(xml) > MAX_BYTES or b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
            raise UserError(env._("The document is damaged."))
        lines = [
            "".join(node.text or "" for node in paragraph.iter(f"{WORD}t"))
            for paragraph in ElementTree.fromstring(xml).iter(f"{WORD}p")
        ]
    except UserError:
        raise
    except Exception as error:  # noqa: BLE001 - a broken file, whatever the parser calls it
        raise UserError(env._("The document is damaged.")) from error
    text = "\n".join(line for line in lines if line.strip())
    if not text:
        raise UserError(env._("The document has no text."))
    return text[:MAX_TEXT]
