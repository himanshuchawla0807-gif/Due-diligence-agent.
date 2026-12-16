import pytest

from backend.report import format_due_diligence_report


def report_for(value):
    metric = {"metric": "Refunds", "value": value, "file_name": "ledger.csv",
              "unit": "USD", "period": "Q3"}
    return format_due_diligence_report(
        [{"finding": "Check the ledger", "source_file": "ledger.csv"}],
        [{"file_name": "ledger.csv", "_citation_id": "ledger", "validated_metrics": [metric]}],
    )


@pytest.mark.parametrize("value", [0, 0.0, "0", -10, "1,200"])
def test_metric_keeps_zero_period_unit_and_source(value):
    assert f"| Refunds | {value} | USD | Q3 | <c>ledger</c> |" in report_for(value)


@pytest.mark.parametrize("value", [None, "", "   ", False, True, float("nan"), float("inf"), {}])
def test_invalid_metric_never_becomes_a_report_number(value):
    assert "No clean financial metric table" in report_for(value)


def test_different_units_are_tabulated_without_a_shared_chart_axis():
    metric = {"metric": "Sales", "value": 50, "file_name": "a", "unit": "USD", "period": 2025}
    other = {**metric, "metric": "Growth", "unit": "%", "value": 12}
    report = format_due_diligence_report(
        [{"finding": "Check sales"}], [{"validated_metrics": [None, metric, other]}],
    )
    assert "| Sales | 50 | USD | 2025 |" in report
    assert "| Growth | 12 | % | 2025 |" in report
    assert "*Bar chart of financial and operating metrics*" not in report
