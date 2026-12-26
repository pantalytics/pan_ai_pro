# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""A provider for scan tests: an HTTP server on this machine that answers in
OpenRouter's shape, so everything up to the socket is the real code. No test
reaches a real provider: the address is always this server's.
"""

import base64
import io
import json
import os
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from odoo import fields
from odoo.tools.pdf import PdfFileWriter

from ..compat import params
from ..hosts import HOSTS
from ..runtime import agent as agent_runtime


def pdf_bytes(pages=1, password=None):
    writer = PdfFileWriter()
    for _page in range(pages):
        writer.add_blank_page(width=200, height=200)
    if password:
        writer.encrypt(password)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


class Provider:
    """`answers` is walked one per request, the last one again and again: a
    dict is the document as the model read it, a string is plain text, an
    integer an HTTP error, None closes the connection."""

    COST = 0.0125

    def __init__(self):
        self.answers = []
        self.requests = []
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                provider.requests.append(body)
                turn = min(len(provider.requests), len(provider.answers)) - 1
                answer = provider.answers[turn] if provider.answers else 500
                if answer is None:
                    self.connection.close()
                    return
                status = answer if isinstance(answer, int) else 200
                payload = provider.payload(body, answer) if status == 200 else {"error": "no"}
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def payload(self, body, answer):
        message = {"role": "assistant", "content": answer if isinstance(answer, str) else None}
        if isinstance(answer, dict):
            call = {"name": body["tools"][0]["function"]["name"], "arguments": json.dumps(answer)}
            message["tool_calls"] = [{"id": "c1", "type": "function", "function": call}]
        return {
            "id": "gen-1",
            "object": "chat.completion",
            "created": 1,
            "model": body["model"],
            "provider": "Test",
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": "tool_calls" if isinstance(answer, dict) else "stop",
                    "native_finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 1000,
                "completion_tokens": 100,
                "total_tokens": 1100,
                "cost": self.COST,
            },
        }

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class ScanTools:
    """Mixed into a test case: a connected AI Pro whose provider is ours."""

    def setUp(self):
        super().setUp()
        self.provider = Provider()
        self.addCleanup(self.provider.close)
        address = patch.dict(os.environ, {HOSTS["openrouter"].env: self.provider.url})
        address.start()
        self.addCleanup(address.stop)
        # AiProCase puts an offline model here; the model is real, its host is not
        agent_runtime.TEST_MODEL = None
        env = self.env(su=True)
        params(env).set_str("pan_ai.openrouter_key", "sk-or-test")
        env["pan_ai.license"].search([]).unlink()
        self.license = env["pan_ai.license"].create(
            {
                "status": "active",
                "key": "mp_test",
                "plan": "beta",
                "valid_until": fields.Datetime.now() + timedelta(days=7),
            }
        )

    def attach(self, record, raw=None, name="document.pdf", mimetype="application/pdf"):
        raw = pdf_bytes() if raw is None else raw
        return (
            self.env["ir.attachment"]
            .sudo()
            .create(
                {
                    "name": name,
                    "raw": raw,
                    "mimetype": mimetype,
                    "res_model": record._name,
                    "res_id": record.id,
                }
            )
        )

    def mail_in(self, model, sender, to="in@example.com", subject="document"):
        """The record a mail with one PDF makes."""
        content = base64.b64encode(pdf_bytes()).decode()
        lines = [
            f"From: {sender}",
            f"To: {to}",
            f"Subject: {subject}",
            f"Message-ID: <{model}-{len(self.provider.requests)}@example.com>",
            "MIME-Version: 1.0",
            'Content-Type: multipart/mixed; boundary="b"',
            "",
            "--b",
            "Content-Type: text/plain",
            "",
            "See attached",
            "--b",
            'Content-Type: application/pdf; name="document.pdf"',
            'Content-Disposition: attachment; filename="document.pdf"',
            "Content-Transfer-Encoding: base64",
            "",
            content,
            "--b--",
            "",
        ]
        made = self.env["mail.thread"].sudo().message_process(model, "\r\n".join(lines))
        # an id in 19, a record in 20
        return self.env[model].browse(made if isinstance(made, int) else made.id)

    def scans(self, record):
        return (
            self.env["pan_ai.run"]
            .sudo()
            .search(
                [
                    ("kind", "=", "scan"),
                    ("thread_id.res_model", "=", record._name),
                    ("thread_id.res_id", "=", record.id),
                ]
            )
        )

    def serve(self, record, *answers):
        """What the worker does with this record's waiting scan."""
        if answers:
            self.provider.answers = list(answers)
        run = self.scans(record)[:1]
        self.assertEqual(run.status, "running", run.error)
        self.assertTrue(run._run_now("cron"))
        record.invalidate_recordset()
        return run

    def points(self, record):
        html = str(record.pan_ai_scan_points or "")
        return [part.split("</li>")[0] for part in html.split("<li>")[1:]]
