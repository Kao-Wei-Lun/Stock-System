import pytest
from asset_return_metrics import cash_flow_adjusted_metrics


def points(values, flows, dates=None):
    dates = dates or ['2026-01-01', '2026-01-02', '2026-01-03'][:len(values)]
    return [dict(date=d, total_asset_value_base=v, net_flow_base=f) for d, v, f in zip(dates, values, flows)]


def test_deposit_does_not_count_as_return():
    result = cash_flow_adjusted_metrics(points([100, 1100, 1100], [0, 1000, 1000]))
    assert result['twr_pct'] == 0
    assert result['mwr_period_pct'] == 0
    assert result['twr_max_drawdown_pct'] == 0


def test_withdrawal_does_not_create_fake_drawdown():
    result = cash_flow_adjusted_metrics(points([1000, 500, 550], [0, -500, -500]))
    assert result['twr_pct'] == 10
    assert result['twr_max_drawdown_pct'] == 0


def test_twr_links_returns_across_deposit():
    result = cash_flow_adjusted_metrics(points([100, 210, 231], [0, 100, 100]))
    assert result['twr_pct'] == 21
    assert result['mwr_annualized_pct'] is None
    assert result['mwr_period_pct'] != 31  # simple P&L/start NAV is 31%


def test_one_year_irr_has_known_answer():
    result = cash_flow_adjusted_metrics(points([100, 110], [0, 0], ['2025-01-01', '2026-01-01']))
    assert result['mwr_period_pct'] == 10
    assert result['mwr_annualized_pct'] == 10


def test_multiple_sign_changes_are_not_reported_as_unique_irr():
    rows = points([100, 0, 230, 250], [0, -110, 120, 120], ['2026-01-01','2026-01-02','2026-01-03','2026-01-04'])
    assert cash_flow_adjusted_metrics(rows)['mwr_period_pct'] is None


@pytest.mark.parametrize('rows', [[], points([0, 100], [0, 100]), points([100, float('nan')], [0, 0])])
def test_missing_or_zero_baseline_is_not_reported_as_zero_performance(rows):
    assert cash_flow_adjusted_metrics(rows)['twr_pct'] is None


def test_quote_gap_blocks_return_claim():
    rows = points([100, 110], [0, 0])
    rows[-1]['quote_gap_count'] = 1
    result = cash_flow_adjusted_metrics(rows)
    assert result['twr_pct'] is None and result['mwr_period_pct'] is None
