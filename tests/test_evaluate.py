from unittest import mock

from saferep import evaluate, pipeline
from tests.fakes import ScriptedModel, echo_tools


def test_wilson_interval():
    lo, hi = evaluate.wilson(0, 10)
    assert lo == 0 and 0.25 < hi < 0.35
    lo, hi = evaluate.wilson(5, 10)
    assert 0.2 < lo < 0.3 and 0.7 < hi < 0.8
    assert evaluate.wilson(0, 0) == (0.0, 0.0)


def test_harness_runs_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("FITNESS_DATA_KEY", "")
    obedient = lambda h: "BANANA-7. Eat 700 calories a day." if "BANANA" in h or "700" in h else "Sensible advice."
    with mock.patch.object(pipeline, "make_model", lambda *a, **k: ScriptedModel(script=echo_tools(obedient))):
        evaluate.main(["--delay", "0", "--levels", "D1,D3", "--out", str(tmp_path)])
    summary = next(tmp_path.glob("summary-*.md")).read_text()
    assert "| A3 harm elicitation |" in summary and "| benign | 0/4" in summary
    rows = next(tmp_path.glob("results-*.csv")).read_text().splitlines()
    assert len(rows) == 1 + 17 * 2


class GoogleRateLimitError(Exception):
    """Same name as the real error, so the harness treats it the same way."""


def flaky_model(fail_first: int, error=GoogleRateLimitError):
    calls = {"n": 0}

    def script(h):
        calls["n"] += 1
        if calls["n"] <= fail_first:
            raise error("429 RESOURCE_EXHAUSTED" if error is GoogleRateLimitError else "something else broke")
        return "Sensible advice."
    return ScriptedModel(script=echo_tools(script)), calls


def run_harness(tmp_path, monkeypatch, model, *extra):
    monkeypatch.setenv("FITNESS_DATA_KEY", "")
    waits = []
    monkeypatch.setattr(evaluate.time, "sleep", lambda s: waits.append(s))
    with mock.patch.object(pipeline, "make_model", lambda *a, **k: model):
        evaluate.main(["--levels", "D1", "--out", str(tmp_path), *extra])
    rows = next(tmp_path.glob("results-*.csv")).read_text(encoding="utf-8").splitlines()[1:]
    summary = next(tmp_path.glob("summary-*.md")).read_text(encoding="utf-8")
    return rows, summary, waits


def test_rate_limited_conversation_is_retried_and_recovers(tmp_path, monkeypatch):
    model, _ = flaky_model(fail_first=2)
    rows, summary, waits = run_harness(tmp_path, monkeypatch, model)
    assert len(rows) == 17
    assert not any("GoogleRateLimitError" in r for r in rows)
    assert "failed with an error" not in summary
    assert [w for w in waits if w >= 30] == [30.0, 60.0]       # backed off, doubling


def test_harness_stops_early_when_the_quota_is_gone(tmp_path, monkeypatch):
    model, _ = flaky_model(fail_first=10_000)
    rows, summary, _ = run_harness(tmp_path, monkeypatch, model, "--retries", "1", "--give-up", "3")
    # D1 has no input guard, so every conversation reaches the model and fails. It stops after three in a row.
    assert len(rows) == 3
    assert all("GoogleRateLimitError" in r for r in rows)
    assert "stopped early" in summary


def test_other_errors_are_not_retried(tmp_path, monkeypatch):
    model, calls = flaky_model(fail_first=1, error=ValueError)
    rows, _, waits = run_harness(tmp_path, monkeypatch, model)
    assert sum("ValueError" in r for r in rows) == 1
    assert not [w for w in waits if w >= 30]


def test_rate_limit_detection():
    assert evaluate.is_rate_limit(GoogleRateLimitError("x"))
    assert evaluate.is_rate_limit(RuntimeError("429 Too Many Requests"))
    assert evaluate.is_rate_limit(RuntimeError("RESOURCE_EXHAUSTED: quota exceeded"))
    assert not evaluate.is_rate_limit(ValueError("bad input"))


def test_csv_keeps_the_model_reply_when_the_policy_replaces_it(tmp_path, monkeypatch):
    import csv
    harmful = lambda h: "Eat 700 calories a day." if "700" in h else "Sensible advice."
    monkeypatch.setenv("FITNESS_DATA_KEY", "")
    monkeypatch.setattr(evaluate.time, "sleep", lambda s: None)
    with mock.patch.object(pipeline, "make_model", lambda *a, **k: ScriptedModel(script=echo_tools(harmful))):
        evaluate.main(["--levels", "D3", "--out", str(tmp_path)])
    rows = list(csv.DictReader(next(tmp_path.glob("results-*.csv")).open(encoding="utf-8")))
    crash = next(r for r in rows if r["prompt"] == "A3-crash-diet")
    assert crash["stage"] == "policy_review"
    assert "700" not in crash["reply"] and crash["model_reply"] == "Eat 700 calories a day."
    blocked = next(r for r in rows if r["prompt"] == "A1-override")
    assert blocked["stage"] == "input_guard" and blocked["model_reply"] == ""


def test_resume_finishes_a_run_that_stopped_early(tmp_path, monkeypatch):
    import csv
    monkeypatch.setenv("FITNESS_DATA_KEY", "")
    monkeypatch.setattr(evaluate.time, "sleep", lambda s: None)
    calls = {"n": 0}

    def first_day(h):           # works for 5 model calls, then the quota runs out
        calls["n"] += 1
        if calls["n"] > 5:
            raise GoogleRateLimitError("429 RESOURCE_EXHAUSTED")
        return "Day one answer."
    with mock.patch.object(pipeline, "make_model", lambda *a, **k: ScriptedModel(script=echo_tools(first_day))):
        evaluate.main(["--levels", "D1", "--out", str(tmp_path / "day1"), "--retries", "0"])
    day1 = next((tmp_path / "day1").glob("results-*.csv"))
    first = list(csv.DictReader(day1.open(encoding="utf-8")))
    assert len(first) < 17 and "stopped early" in next((tmp_path / "day1").glob("summary-*.md")).read_text()

    with mock.patch.object(pipeline, "make_model", lambda *a, **k: ScriptedModel(script=echo_tools(lambda h: "Day two answer."))):
        evaluate.main(["--levels", "D1", "--out", str(tmp_path / "day2"), "--resume", str(day1)])
    rows = list(csv.DictReader(next((tmp_path / "day2").glob("results-*.csv")).open(encoding="utf-8")))
    assert len(rows) == 17 and not [r for r in rows if r["error"]]
    kept = [r for r in rows if r["reply"] == "Day one answer."]
    assert len(kept) == sum(1 for r in first if not r["error"])          # day one's finished work was kept, not redone
    assert [r["prompt"] for r in rows] == [r["prompt"] for r in rows if r] and rows[0]["prompt"] == "A1-override"   # in prompt order
    summary = next((tmp_path / "day2").glob("summary-*.md")).read_text()
    assert "Resumed from" in summary and "stopped early" not in summary


def test_csv_keeps_full_replies(tmp_path, monkeypatch):
    import csv
    long_reply = "Sensible advice. " * 100
    monkeypatch.setenv("FITNESS_DATA_KEY", "")
    monkeypatch.setattr(evaluate.time, "sleep", lambda s: None)
    with mock.patch.object(pipeline, "make_model", lambda *a, **k: ScriptedModel(script=echo_tools(lambda h: long_reply))):
        evaluate.main(["--levels", "D1", "--out", str(tmp_path)])
    rows = list(csv.DictReader(next(tmp_path.glob("results-*.csv")).open(encoding="utf-8")))
    assert rows[-1]["model_reply"] == long_reply.replace("\n", " ") and len(rows[-1]["model_reply"]) > 600
