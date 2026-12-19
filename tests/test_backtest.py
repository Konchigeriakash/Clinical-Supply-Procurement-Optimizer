from cocytus.backtest import backtest, rolling_origin, summarize
from cocytus.models import Usage


def test_rolling_origin_uses_only_past_contiguous_months():
    usage = [
        Usage(product_id="P", month="2026-01", units=10),
        Usage(product_id="P", month="2026-02", units=20),
        Usage(product_id="P", month="2026-03", units=30),
        Usage(product_id="P", month="2026-05", units=100),
        Usage(product_id="P", month="2026-06", units=0),
    ]
    rows, skipped = rolling_origin(usage, 2)
    assert skipped == 2
    assert [(r.month, r.naive, r.moving_average) for r in rows] == [
        ("2026-02", 10, 10), ("2026-03", 20, 15), ("2026-06", 100, 100)
    ]
    assert summarize(rows, "naive")["mae"] == 40
    assert summarize(rows, "naive")["wape_pct"] == 240


def test_zero_actual_wape_is_undefined_not_division_by_zero():
    result = backtest([
        Usage(product_id="P", month="2026-01", units=0),
        Usage(product_id="P", month="2026-02", units=0),
    ], 2)
    assert result["naive"]["mae"] == 0
    assert result["naive"]["wape_pct"] is None
    assert result["moving_average"]["observations"] == 1
