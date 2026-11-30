import pytest

from tests.eval.run_eval import run_evaluation


@pytest.mark.asyncio
async def test_phase0_baseline_eval_harness_runs_and_reports_traps():
    metrics = await run_evaluation()
    assert metrics.total_cases >= 12
    # Record baseline: print metrics summary for visibility in pytest -s
    print("\nPhase 0 Baseline Metrics:", {
        "total": metrics.total_cases,
        "false_answer_rate": metrics.false_answer_rate,
        "false_abstention_rate": metrics.false_abstention_rate,
        "answer_accuracy": metrics.answer_accuracy,
        "citation_accuracy": metrics.citation_accuracy,
    })
    for d in metrics.details:
        if not (d["status_match"] and d["content_ok"]):
            print("BASELINE TRAP FAILURE:", d)
    assert metrics.total_cases == len(metrics.details)
