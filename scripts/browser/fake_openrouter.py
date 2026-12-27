# Copyright 2025-2026 Pantalytics B.V. All rights reserved.
# SPDX-License-Identifier: Elastic-2.0
"""An OpenAI-compatible stand-in for openrouter.ai, for a browser check and
CI: streams one tool call (search_records on res.partner) on the first
request of a conversation and a short markdown answer on the next, token
by token, with `usage` and a `cost` like OpenRouter's. A scan (the model may
only answer in one shape) gets the same bill, receipt or CV every time.

    python fake_openrouter.py 8091

Point the Odoo under test at it with PAN_AI_PRO_OPENROUTER_BASE_URL
(read by runtime/agent.py only when set; production never sets it).
"""

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8091
ANSWER = "There are **{n}** contacts. The first one is {name}.\n\n| Name |\n|---|\n| {name} |"


BILL = {
    "vendor_name": "Papierhandel Noord B.V.",
    "vendor_vat": "NL820646660B01",
    "bank_accounts": ["NL91 ABNA 0417 1643 00"],
    "number": "2026-0042",
    "bill_date": "2026-11-03",
    "due_date": "2026-12-03",
    "currency": "EUR",
    "payment_reference": "2026-0042",
    "lines": [
        {"description": "Paper A4", "quantity": 10, "unit_price": 4.5, "amount": 45}
        | {"tax_percent": 21, "tax_category": "S"},
        {"description": "Coffee", "quantity": 2, "unit_price": 10, "amount": 20}
        | {"tax_percent": 9, "tax_category": "S"},
    ],
    "total_untaxed": 65,
    "total_tax": 11.25,
    "total": 76.25,
}
RECEIPT = {
    "description": "Lunch for two",
    "vendor_name": "Brasserie Noord",
    "receipt_date": "2026-11-12",
    "currency": "EUR",
    "total": 54.5,
    "total_tax": 4.5,
    "tax_percents": [9],
    "category": "Meals",
}
CV = {
    "name": "Robin Voorbeeld",
    "email": "robin@example.com",
    "phone": "+31 6 12345678",
    "linkedin": "linkedin.com/in/robin-voorbeeld",
    "skills": ["Python", "Juggling"],
}
SCAN_SECONDS = 4


def scan(body):
    """The answer to a request whose only tool is the answer's shape."""
    [tool] = body["tools"]
    asked = tool["function"]["parameters"]["properties"]
    answer = BILL if "document_type" in asked else RECEIPT if "is_receipt" in asked else CV
    call = {"name": tool["function"]["name"], "arguments": json.dumps(answer)}
    message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": "call_1", "type": "function", "function": call}],
    }
    return {
        "id": "fake",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": body.get("model", "fake"),
        "provider": "Fake",
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": "tool_calls",
                "native_finish_reason": "tool_calls",
            }
        ],
        "usage": {
            "prompt_tokens": 1800,
            "completion_tokens": 300,
            "total_tokens": 2100,
            "cost": 0.0099,
        },
    }


def sse(obj):
    return f"data: {json.dumps(obj)}\n\n".encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if not body.get("stream") and len(body.get("tools") or []) == 1:
            time.sleep(SCAN_SECONDS)
            raw = json.dumps(scan(body)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        messages = body.get("messages", [])
        had_tool = any(m.get("role") == "tool" for m in messages)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        base = {
            "id": "fake",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": body.get("model", "fake"),
        }
        if not had_tool and any(
            t["function"]["name"] == "search_records" for t in body.get("tools", [])
        ):
            args = json.dumps(
                {"model": "res.partner", "domain": [], "fields": ["name"], "limit": 5}
            )
            self.wfile.write(
                sse(
                    {
                        **base,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "role": "assistant",
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_1",
                                            "type": "function",
                                            "function": {"name": "search_records", "arguments": ""},
                                        }
                                    ],
                                },
                                "finish_reason": None,
                            }
                        ],
                    }
                )
            )
            for i in range(0, len(args), 12):
                self.wfile.write(
                    sse(
                        {
                            **base,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "function": {"arguments": args[i : i + 12]},
                                            }
                                        ]
                                    },
                                    "finish_reason": None,
                                }
                            ],
                        }
                    )
                )
                self.wfile.flush()
            self.wfile.write(
                sse(
                    {
                        **base,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                        "usage": {
                            "prompt_tokens": 120,
                            "completion_tokens": 20,
                            "total_tokens": 140,
                            "cost": 0.0004,
                        },
                    }
                )
            )
        else:
            n, name = 0, "nobody"
            for m in messages:
                if m.get("role") == "tool":
                    try:
                        data = json.loads(m["content"])
                        n = data.get("count", 0)
                        name = (data.get("records") or [{}])[0].get("name", name)
                    except Exception:  # noqa: BLE001 - a stub
                        pass
            text = ANSWER.format(n=n, name=name)
            self.wfile.write(
                sse(
                    {
                        **base,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"role": "assistant", "content": ""},
                                "finish_reason": None,
                            }
                        ],
                    }
                )
            )
            for tok in text.split(" "):
                self.wfile.write(
                    sse(
                        {
                            **base,
                            "choices": [
                                {"index": 0, "delta": {"content": tok + " "}, "finish_reason": None}
                            ],
                        }
                    )
                )
                self.wfile.flush()
                time.sleep(0.02)
            self.wfile.write(
                sse(
                    {
                        **base,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        "usage": {
                            "prompt_tokens": 200,
                            "completion_tokens": 40,
                            "total_tokens": 240,
                            "cost": 0.0009,
                        },
                    }
                )
            )
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


if __name__ == "__main__":
    print(f"fake openrouter on :{PORT}", flush=True)
    HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
