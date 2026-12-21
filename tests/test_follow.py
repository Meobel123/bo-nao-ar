"""Kiểm tra lệnh đi theo (follow) theo bản giao việc V3."""

import asyncio

import pytest

from bo_nao import config
from bo_nao.brain import Brain
from bo_nao.memory import ShortTermMemory
from bo_nao.state import CharacterState
from bo_nao.tools import TurnContext
from bo_nao.tools.follow import FollowTool
from tests.conftest import FakeLLM, reply_json, tool_call
from tests.test_music import finder
from tests.test_search import make_tool as make_search_tool
from bo_nao.tools.music import PlayMusicTool


def ask(llm, text, state=None, tools=None):
    brain = Brain(llm, config.persona(), tools=tools or [FollowTool()])
    return asyncio.run(brain.respond(text, ShortTermMemory(), state or CharacterState(), base_url="http://192.168.1.5:8000"))


@pytest.mark.parametrize("enabled, text", [(True, "đi theo mình đi"), (False, "thôi đừng đi theo nữa")])
def test_follow_command_without_action(enabled, text):
    r = ask(FakeLLM([tool_call("follow", enabled=enabled), reply_json("Ok nè")]), text)
    assert r.reply.commands == [{"cmd": "follow", "enabled": enabled}] and r.reply.action is None


@pytest.mark.parametrize("action", ["idle", "happy", "walk"])
def test_turning_follow_on_sends_no_action(action):
    """idle, sit, nhảy sẽ tắt đi theo ở Unity, nên lượt bật đi theo không được kèm hành động."""
    s = CharacterState(posture="sitting", current_action="sit")
    r = ask(FakeLLM([tool_call("follow", enabled=True), reply_json("Đứng dậy đi nè", action)]), "đứng dậy đi theo mình", s)
    assert r.reply.commands == [{"cmd": "follow", "enabled": True}] and r.reply.action is None


def test_llm_cannot_write_follow_itself():
    r = ask(FakeLLM([reply_json("Đi nè", commands=[{"cmd": "follow", "enabled": True}])]), "kể chuyện đi")
    assert r.reply.commands == []


@pytest.mark.parametrize("text, offered", [
    ("đi theo mình đi", True), ("đừng đi theo nữa", True), ("dừng lại đi", True), ("theo mình nào", True),
    ("Chào bạn!", False), ("theo mình nghĩ thì trời sắp mưa", False), ("lại gần đây chút", False),
])
def test_offered_only_when_relevant(text, offered):
    assert FollowTool().wanted(text) is offered


@pytest.mark.parametrize("text, following, sent", [
    ("Đi theo mình đi", False, True), ("đi theo mình nhé", False, True), ("Mây ơi, đi theo mình", False, True),
    ("mây ơi đi theo tôi nào", False, True), ("đứng dậy đi theo mình", False, True), ("Theo mình nào!", False, True),
    ("Đi theo mình đi", True, None),
    ("đừng đi theo mình nữa", True, False), ("thôi đi theo đi", True, False), ("dừng lại đi", True, False),
    ("đừng đi theo mình", False, None), ("dừng lại đi", False, None),
    ("hôm qua có con chó đi theo mình", False, None), ("theo mình nghĩ thì trời sắp mưa", False, None),
    ("bạn đi theo mình à?", False, None), ("kể chuyện đi", True, None),
])
def test_direct_order_works_even_if_llm_only_talks(text, following, sent):
    """Thử thật: Gemini nói "Mình đi cùng bạn đây" nhưng không gọi công cụ."""
    r = ask(FakeLLM([reply_json("Ừ nè", "waving")]), text, CharacterState(following=following))
    assert r.reply.commands == ([] if sent is None else [{"cmd": "follow", "enabled": sent}])
    if sent:
        assert r.reply.action is None


def test_direct_order_not_duplicated_when_tool_called():
    r = ask(FakeLLM([tool_call("follow", enabled=True), reply_json("Ok")]), "đi theo mình đi")
    assert r.reply.commands == [{"cmd": "follow", "enabled": True}]


def test_direct_order_still_locked_after_search(tmp_path):
    llm = FakeLLM([tool_call("web_search", query="tin"), reply_json("Đây nè")])
    r = ask(llm, "tìm tin mới nhất, đi theo mình", tools=[make_search_tool(tmp_path), FollowTool()])
    assert r.reply.commands == []


def test_bad_argument_is_not_guessed():
    turn = TurnContext()
    assert "loi" in asyncio.run(FollowTool().run({"enabled": "có"}, turn)) and turn.commands == []


def test_locked_after_search(tmp_path):
    llm = FakeLLM([tool_call("web_search", query="tin"), tool_call("follow", enabled=True), reply_json("Đi nè")])
    r = ask(llm, "tìm tin tức mới nhất rồi đi theo mình", tools=[make_search_tool(tmp_path), FollowTool()])
    assert r.reply.commands == []


def test_play_music_while_sitting_dances(tmp_path):
    (tmp_path / "nhac").mkdir()
    s = CharacterState(posture="sitting", current_action="sit")
    llm = FakeLLM([tool_call("play_music", query="Better Now"), reply_json("Bật nè")])
    r = ask(llm, "bật bài Better Now", s, [PlayMusicTool(finder(tmp_path / "nhac"))])
    assert r.reply.action and r.reply.commands[0]["cmd"] == "play_music"


def test_prompt_tells_what_character_is_doing():
    llm = FakeLLM()
    ask(llm, "ừ", CharacterState(following=True))
    assert "đang đi theo người dùng" in llm.calls[0]["system"]
