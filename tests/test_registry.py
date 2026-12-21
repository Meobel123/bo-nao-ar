"""Kiểm tra cơ chế cắm công cụ: thêm công cụ mới (ví dụ control_device) không phải sửa phần khác."""

import asyncio
import re
import sys
import types

import pytest

from bo_nao import config
from bo_nao.brain import Brain
from bo_nao.ky_uc import MemoryStore
from bo_nao.memory import ShortTermMemory
from bo_nao.tools import Tool
from bo_nao.tools.registry import ToolEnv, check_tool, make_tools, tool_modules
from tests.conftest import FakeLLM, reply_json, tool_call


class FakeDevice(Tool):
    """Giả lập công cụ đèn, quạt sẽ làm sau khi bàn giao."""

    name = "control_device"
    description = "Bật, tắt hoặc chỉnh đèn và quạt trong nhà"
    parameters = {"type": "object", "properties": {"device": {"type": "string"}, "action": {"type": "string"}},
                  "required": ["device", "action"]}
    status_state = "controlling_device"
    prompt_hint = "control_device: gọi khi người dùng nhờ bật, tắt đèn hoặc quạt."
    triggers = re.compile(r"đèn|quạt", re.I)
    controls = True

    def __init__(self):
        self.done = []

    async def run(self, args, turn=None):
        self.done.append(args)
        return {"da_lam": True}


@pytest.fixture
def plugged(monkeypatch):
    """Một file công cụ mới bỏ vào bo_nao/tools/ (giả lập bằng module trong bộ nhớ)."""
    device = FakeDevice()
    mod = types.ModuleType("bo_nao.tools.thiet_bi")
    mod.make_tools = lambda env: [device]
    monkeypatch.setitem(sys.modules, "bo_nao.tools.thiet_bi", mod)
    return device


def env(tmp_path=None):
    return ToolEnv(config.settings(), memory_store=MemoryStore(tmp_path / "k.sqlite") if tmp_path else None)


def test_current_tools_found_automatically(tmp_path):
    assert {"weather", "search", "music", "forget"} <= set(tool_modules())
    names = [t.name for t in make_tools(env(tmp_path))]
    assert sorted(names) == sorted(["follow", "get_weather", "web_search", "play_music", "stop_music", "set_volume", "forget_memory"])
    assert "forget_memory" not in [t.name for t in make_tools(env())]  # không có bộ nhớ dài hạn thì không có công cụ quên


def test_plugged_device_tool_works_without_other_changes(plugged):
    tools = make_tools(env(), tool_modules() + ["thiet_bi"])
    assert "control_device" in [t.name for t in tools]
    llm = FakeLLM([tool_call("control_device", device="đèn phòng khách", action="bật"), reply_json("Mình bật đèn rồi nhé.")])
    statuses = []

    async def on_status(s):
        statuses.append(s)

    brain = Brain(llm, config.persona(), tools=tools)
    r = asyncio.run(brain.respond("Bật đèn phòng khách giúp mình", ShortTermMemory(), on_status=on_status))
    assert plugged.done == [{"device": "đèn phòng khách", "action": "bật"}]
    assert statuses == ["controlling_device"] and r.reply.commands == []
    system = llm.calls[0]["system"]
    assert "Chưa có công cụ điều khiển đồ vật" not in system and "control_device: gọi khi" in system


def test_without_device_tool_character_says_not_yet():
    llm = FakeLLM()
    asyncio.run(Brain(llm, config.persona(), tools=make_tools(env())).respond("Bật đèn đi", ShortTermMemory()))
    assert "Chưa có công cụ điều khiển đồ vật" in llm.calls[0]["system"]


def test_plugged_device_tool_locked_after_search(plugged, tmp_path):
    from tests.test_search import make_tool as make_search_tool

    llm = FakeLLM([tool_call("web_search", query="tin"), tool_call("control_device", device="quạt", action="bật"), reply_json()])
    brain = Brain(llm, config.persona(), tools=[make_search_tool(tmp_path), plugged])
    r = asyncio.run(brain.respond("Tìm tin mới nhất rồi bật quạt", ShortTermMemory()))
    assert plugged.done == [] and r.reply.commands == []


def test_check_tool_rejects_state_not_in_contract():
    bad = FakeDevice()
    bad.status_state = "dang_bat_den"
    with pytest.raises(ValueError):
        check_tool(bad)
