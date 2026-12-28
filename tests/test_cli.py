"""Slice 15: CLI demo (no paid APIs) proving improvement over the baseline."""

import json

from ragoptima.cli import main


def test_demo_runs_end_to_end_and_reports_improvement(tmp_path, capsys):
    code = main(["demo", "--trials", "10", "--seed", "3", "--data-dir", str(tmp_path),
                 "--json-out", str(tmp_path / "result.json")])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "SIMULATED" in out
    for heading in ("BASELINE", "OPTIMIZED", "HOLDOUT", "Best configuration", "Export"):
        assert heading in out, heading
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["best_score"] > result["baseline_score"]
    assert result["n_trials"] == 10
    assert result["holdout"]["winner"]["answer_correctness"] > 0
    assert result["winner_config"] != result["baseline_config"]
    assert (tmp_path / "ragoptima.db").exists()  # persisted


def test_demo_exit_code_is_nonzero_when_no_improvement_is_found(tmp_path, capsys):
    # a space containing only the baseline value cannot improve on the baseline
    code = main(["demo", "--trials", "3", "--seed", "1", "--data-dir", str(tmp_path),
                 "--only-params", "top_k", "--top-k-range", "5:5"])
    assert code == 2
    assert "no improvement" in capsys.readouterr().out.lower()


def test_cli_rejects_unbounded_runs(tmp_path, capsys):
    code = main(["demo", "--trials", "0", "--data-dir", str(tmp_path)])
    assert code == 1
    assert "trials" in capsys.readouterr().err.lower()


def test_cli_lists_algorithms_and_params(capsys):
    assert main(["params"]) == 0
    out = capsys.readouterr().out
    assert "chunk_size" in out and "re-index" in out.lower()
    assert main(["algorithms"]) == 0
    assert "tpe" in capsys.readouterr().out


def test_final_verdict_line_never_overclaims(tmp_path, capsys):
    """The closing RESULT line must agree with the regression/significance analysis."""
    code = main(["demo", "--trials", "10", "--seed", "3", "--data-dir", str(tmp_path),
                 "--json-out", str(tmp_path / "r.json"), "--quiet"])
    out = capsys.readouterr().out
    assert code == 0
    result = json.loads((tmp_path / "r.json").read_text())
    level = result["report"]["verdict"]["level"]
    assert level in {"confirmed", "directional", "improved_with_regressions", "not_confirmed",
                     "holdout_consumed"}
    final = [line for line in out.splitlines() if line.startswith("RESULT:")][-1]
    assert result["report"]["verdict"]["text"] in final
    if result["regressions"]["has_regressions"]:
        assert "validated on the holdout set" not in final
        assert level == "improved_with_regressions"


def test_analyze_command_reports_recommendations_for_a_stored_study(tmp_path, capsys):
    assert main(["demo", "--trials", "8", "--seed", "3", "--data-dir", str(tmp_path),
                 "--quiet"]) == 0
    capsys.readouterr()
    code = main(["analyze", "latest", "--kind", "all", "--data-dir", str(tmp_path),
                 "--json-out", str(tmp_path / "an.json")])
    out = capsys.readouterr().out
    assert code == 0, out
    for heading in ("== importance ==", "== recommendations ==", "== tradeoffs =="):
        assert heading in out
    assert "supporting trials" in out and "hypotheses" in out
    saved = json.loads((tmp_path / "an.json").read_text())
    assert set(saved) == {"importance", "sensitivity", "correlations", "interactions",
                          "tradeoffs", "recommendations"}


def test_analyze_command_fails_cleanly_without_data_or_study(tmp_path, capsys):
    assert main(["analyze", "latest", "--data-dir", str(tmp_path / "none")]) == 1
    assert "run `ragoptima demo`" in capsys.readouterr().err
    assert main(["demo", "--trials", "3", "--seed", "1", "--data-dir", str(tmp_path),
                 "--quiet"]) in (0, 2)
    capsys.readouterr()
    assert main(["analyze", "no-such-study", "--data-dir", str(tmp_path)]) == 1
    assert "not found" in capsys.readouterr().err
