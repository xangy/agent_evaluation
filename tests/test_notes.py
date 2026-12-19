from __future__ import annotations

import json

import pytest

from agent_evaluation.notes import diagnose
from agent_evaluation.records import run_summary


def _record(submission="missing", **agent_run):
    run = {"exit_code": 0, "timed_out": False, "error": None, "duration_s": 200.0,
           "stdout": {"bytes": 10, "last_line": "done"}, "stderr": {"bytes": 0}}
    run.update(agent_run)
    return {"instance_id": "django__django-1", "agent_run": run, "submission": {"status": submission}}


def _diagnose(tmp_path, record, calls):
    (tmp_path / "inference.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls) + "not json\n")
    return diagnose(record, tmp_path)


TOOL = {"status": "success", "completion_tokens": 76, "output": ["message", "function_call"], "end_time": 100.0}
EMPTY = {"status": "success", "completion_tokens": 1, "output": [], "finish_reason": "completed", "start_time": 110.1}
TEXT = {"status": "success", "completion_tokens": 80, "output": ["reasoning", "message"], "finish_reason": "completed"}


@pytest.mark.parametrize(
    ("record", "calls", "code"),
    [
        (_record(), [TOOL, EMPTY], "empty_reply_after_tool"),
        (_record(), [{**TOOL, "output": ["tool_use"]}, EMPTY], "empty_reply_after_tool"),  # anthropic shape
        (_record(), [TEXT, EMPTY], "empty_reply"),
        (_record(), [TOOL, TEXT], "ended_with_message"),
        (_record(), [TOOL, {**TEXT, "finish_reason": "length"}], "reply_truncated"),
        (_record(), [TOOL, {"status": "failure", "error": "402 Payment Required " + "x" * 500}], "model_call_failed"),
        (_record(), [], "no_model_calls"),
        (_record(timed_out=True, exit_code=None), [TOOL], "agent_timed_out"),
        (_record(exit_code=3), [TOOL, TEXT], "agent_failed"),
        (_record(), [TOOL, {**TOOL, "output": ["function_call"]}], "ended_without_submission"),
        (_record("symlink"), [TOOL], "submission_unusable"),
    ],
)
def test_reason_for_a_missing_submission_comes_from_the_end_of_the_logs(tmp_path, record, calls, code):
    notes = _diagnose(tmp_path, record, calls)
    assert [n["code"] for n in notes] == [code]
    assert notes[0]["suggestion"] and notes[0]["evidence"]["stdout_last_line"] == "done"
    assert all(len(v) <= 200 for v in notes[0]["evidence"].values() if isinstance(v, str))


def test_empty_reply_after_tool_records_how_long_the_tool_ran(tmp_path):
    (note,) = _diagnose(tmp_path, _record(), [TOOL, EMPTY])
    assert note["evidence"]["tool_time_s"] == 10.1
    assert note["evidence"]["last_call"]["completion_tokens"] == 1


def test_no_notes_with_a_submission_or_without_an_agent_run(tmp_path):
    assert _diagnose(tmp_path, _record("file"), [TOOL, EMPTY]) == []
    assert _diagnose(tmp_path, {"instance_id": "x", "error": "setup failed"}, []) == []


def test_run_summary_counts_notes(tmp_path):
    record = _record(timed_out=True, exit_code=None)
    record["notes"] = {"rules_version": 2, "items": diagnose(record, tmp_path)}
    assert run_summary([record, record])["totals"]["notes"] == {"agent_timed_out": 2}
