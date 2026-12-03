import json

from agent_framework.telemetry.events import TraceWriter


def read_lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_each_event_is_one_json_line_with_the_envelope(tmp_path):
    path = tmp_path / "trace.jsonl"
    writer = TraceWriter(path)
    writer.write("session_start", {"mode": "run"})
    writer.write("session_end", {"status": "success"})
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first, second = (json.loads(line) for line in lines)
    assert first["schema_version"] == 1
    assert first["event"] == "session_start"
    assert first["data"] == {"mode": "run"}
    assert second["event"] == "session_end"
    assert first["session_id"] == second["session_id"] == writer.session_id
    assert writer.session_id


def test_write_returns_the_envelope_it_wrote(tmp_path):
    writer = TraceWriter(tmp_path / "trace.jsonl")
    envelope = writer.write("error", {"message": "boom"})
    assert envelope == read_lines(tmp_path / "trace.jsonl")[0]


def test_timestamps_are_utc_and_not_decreasing(tmp_path):
    path = tmp_path / "trace.jsonl"
    writer = TraceWriter(path)
    for index in range(3):
        writer.write("user_turn", {"text": str(index)})
    stamps = [event["ts"] for event in read_lines(path)]
    assert all(stamp.endswith("Z") for stamp in stamps)
    assert stamps == sorted(stamps)


def test_new_session_appends_instead_of_overwriting(tmp_path):
    path = tmp_path / "trace.jsonl"
    first = TraceWriter(path)
    first.write("session_start", {"mode": "run"})
    second = TraceWriter(path)
    second.write("session_start", {"mode": "chat"})
    events = read_lines(path)
    assert [event["data"]["mode"] for event in events] == ["run", "chat"]
    assert events[0]["session_id"] != events[1]["session_id"]


def test_text_with_newlines_and_unicode_stays_on_one_line(tmp_path):
    path = tmp_path / "trace.jsonl"
    writer = TraceWriter(path)
    text = "line one\nline two \u00dcber \u00e9"
    writer.write("user_turn", {"text": text})
    assert len(path.read_text(encoding="utf-8").splitlines()) == 1
    assert read_lines(path)[0]["data"]["text"] == text


def test_tail_returns_the_last_events(tmp_path):
    writer = TraceWriter(tmp_path / "trace.jsonl")
    assert writer.tail() == []
    for index in range(4):
        writer.write("user_turn", {"text": str(index)})
    assert [event["data"]["text"] for event in writer.tail(2)] == ["2", "3"]
