"""Shared test fixtures. Tests never touch the network or the real instance."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from pa.app import Assistant
from pa.channels import ConsoleChannel
from pa.config import Settings
from pa.db import Database

OWNER = "+12065550123"
TODAY = date(2026, 3, 10)


@pytest.fixture
def db():
    database = Database(":memory:")
    yield database
    database.close()


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, owner_phone=OWNER, channel="console")


@pytest.fixture
def channel():
    return ConsoleChannel(printer=lambda *_: None)


@pytest.fixture
def assistant(settings, db, channel):
    return Assistant(settings, db=db, channel=channel)


# ----------------------------------------------------------- fake language model
def text_block(text):
    return SimpleNamespace(type="text", text=text)


def tool_block(name, args, id_="tu_1"):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=args)


def response(*blocks, stop_reason=None):
    if stop_reason is None:
        stop_reason = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
    return SimpleNamespace(stop_reason=stop_reason, content=list(blocks))


class FakeLLM:
    """Replays scripted responses and records every request it receives."""

    def __init__(self, responses=(), snippet="A fresh snippet."):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.snippet = snippet

    def create(self, **kwargs):
        # Copy the message list: the agent keeps appending to it.
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        if not self.responses:
            raise AssertionError("FakeLLM ran out of scripted responses")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def generate_snippet(self, prompt, *, max_words, today, avoid=None):
        self.calls.append({"snippet_prompt": prompt, "avoid": list(avoid or [])})
        return self.snippet
