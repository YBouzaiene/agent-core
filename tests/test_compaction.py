"""Deterministic compaction: safe cut, bounded untrusted summary, /compact command."""

from agent_framework import compaction
from tests.test_chat_review_commands import feed
from tests.test_review_mode import events, make


def call(identifier, name="read_file", arguments="{}"):
    return {
        "id": identifier,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def history():
    return [
        {"role": "user", "content": "constraint: keep LEVEL at 6"},
        {"role": "assistant", "content": "", "tool_calls": [call("c1")]},
        {"role": "tool", "tool_call_id": "c1", "content": "file text"},
        {"role": "assistant", "content": "done one"},
        {"role": "user", "content": "second"},
        {"role": "assistant", "content": "done two"},
        {"role": "user", "content": "third"},
        {"role": "assistant", "content": "done three"},
    ]


def test_compact_keeps_tail_and_pairs():
    new, count, summary = compaction.compact(history())
    assert count == 4
    assert new[0]["role"] == "assistant" and new[0]["content"] == summary
    assert [m["content"] for m in new[1:]] == ["second", "done two", "third", "done three"]
    assert len(new) < len(history())
    assert "untrusted" in summary
    assert "constraint: keep LEVEL at 6" in summary
    assert "call c1 read_file" in summary
    assert "result of c1" in summary


def test_nothing_to_compact_without_a_user_message_in_the_tail():
    short = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    assert compaction.compact(short) is None
    assert compaction.compact([]) is None


def test_long_summary_is_shortened_and_bounded():
    big = [{"role": "user", "content": "x" * 5000} for _ in range(60)]
    summary = compaction.summarise(big)
    assert 0 < len(summary) <= compaction.SUMMARY_LIMIT


def test_hard_limit_truncates_when_lines_stay_too_long():
    many = [{"role": "user", "content": "y"} for _ in range(900)]
    summary = compaction.summarise(many)
    assert len(summary) <= compaction.SUMMARY_LIMIT


def test_shorten_keeps_start_and_end():
    text = "START" + "m" * 500 + "END"
    short = compaction._shorten(text, 40)
    assert short.startswith("START") and short.endswith("END") and len(short) <= 40
    assert compaction._shorten("abc", 40) == "abc"


def test_compact_command_records_event_and_keeps_usage(tmp_path, monkeypatch, capsys):
    app, client, trace, _ = make(tmp_path, [{"content": "x"}], "chat")
    app.history = history()
    before = app.usage
    feed(monkeypatch, ["/compact", "/compact"])
    app.chat()
    out = capsys.readouterr().out
    assert "Compacted 4 messages." in out
    assert "Nothing to compact." in out
    records = [e["data"] for e in events(trace) if e["event"] == "compaction"]
    assert len(records) == 1 and records[0]["compacted_messages"] == 4
    assert 0 < len(records[0]["summary"]) <= 4000
    assert app.usage == before
    assert len(app.history) == 5
