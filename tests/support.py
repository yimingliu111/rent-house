"""Script provider messages in tests; the normal tool loop and SQLite remain real."""
import json
from datetime import timedelta
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from backend import agent, domain, llm


def tool(name, **arguments):
    return {"tool_calls": [{"id": "call_" + name, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}]}


def lookup(kind, **params):
    return tool("lookup_records", kind=kind, **params)


def roster(category):
    return tool("find_workers", category=category)


def create(description, category="general", **params):
    return tool("create_ticket", title=description[:32], description=description, category=category, **params)


def update(action, ticket_id, **params):
    return tool("update_ticket", action=action, ticket_id=ticket_id, **params)


def tomorrow(hour=14):
    return f"{(domain.now() + timedelta(days=1)).date()} {hour:02d}:00"


def scripted(*steps):
    messages = [{"content": step} if isinstance(step, str) else step for step in steps]
    if not messages or "tool_calls" in messages[-1]:
        messages.append({"content": "请查看实际处理记录。"})
    return patch.object(llm, "complete", side_effect=messages)


class RepairCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "repair.sqlite3"
        self.store = domain.Store(self.path)
        config = patch.dict(os.environ, {
            "LLM_BASE_URL": "http://127.0.0.1:1/v1", "LLM_MODEL": "test", "LLM_API_KEY": "",
        })
        config.start()
        self.addCleanup(config.stop)


class DialogCase(RepairCase):
    def setUp(self):
        super().setUp()
        self.history = []
        self.request_number = 0

    def say(self, message, *steps):
        with scripted(*steps):
            return self.send(message)

    def send(self, message):
        self.request_number += 1
        turn = agent.run_turn(self.store, self.history, message, str(self.request_number))
        self.history.extend([
            {"role": "user", "content": message},
            {"role": "assistant", "content": turn["reply"], "context": turn["context"],
             "trace": turn["trace"], "mode": turn["mode"]},
        ])
        return turn
