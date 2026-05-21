import json
import pytest
import sqlite3
import tempfile
import time
from pathlib import Path
from src.paper_trader import (
    PaperTrader,
    calculate_net_edge,
    calculate_max_fill_size,
    should_trade,
    evaluate_after_latency,
    FILL_FULL,
    FILL_PARTIAL,
    FILL_FAILED_LEG,
    FILL_SKIPPED,
)
from src.storage import StorageManager


# ══════════════════════════════════════════════════════════════
# 1. Net Edge 计算测试
# ══════════════════════════════════════════════════════════════

def test_net_edge_positive():
    """有正向净利润的场景: YES 0.45 + NO 0.50 = 0.95, edge = 0.05"""
    gross_edge, net_edge, total_cost = calculate_net_edge(
        yes_ask=0.45, no_ask=0.50,
        fee_buffer=0.002, slippage_buffer=0.002
    )
    assert gross_edge == pytest.approx(0.05)
    assert total_cost == pytest.approx(0.004)
    assert net_edge == pytest.approx(0.046)


def test_net_edge_negative():
    """无利润: YES 0.52 + NO 0.50 = 1.02, edge = -0.02"""
    gross_edge, net_edge, total_cost = calculate_net_edge(
        yes_ask=0.52, no_ask=0.50,
        fee_buffer=0.002, slippage_buffer=0.002
    )
    assert gross_edge == pytest.approx(-0.02)
    assert net_edge == pytest.approx(-0.024)


def test_net_edge_marginal():
    """边际: gross_edge 刚好等于成本，net_edge 为 0"""
    gross_edge, net_edge, total_cost = calculate_net_edge(
        yes_ask=0.498, no_ask=0.498,
        fee_buffer=0.002, slippage_buffer=0.002
    )
    assert gross_edge == pytest.approx(0.004)
    assert net_edge == pytest.approx(0.0)


def test_net_edge_with_different_buffers():
    """不同费用/滑点组合下的 net edge"""
    gross_edge, net_edge, _ = calculate_net_edge(
        yes_ask=0.45, no_ask=0.50,
        fee_buffer=0.01, slippage_buffer=0.005
    )
    assert gross_edge == pytest.approx(0.05)
    assert net_edge == pytest.approx(0.035)


# ══════════════════════════════════════════════════════════════
# 2. Max Fill Size 计算测试
# ══════════════════════════════════════════════════════════════

def test_max_fill_size_yes_is_smallest():
    assert calculate_max_fill_size(10.0, 50.0, 100.0) == 10.0


def test_max_fill_size_no_is_smallest():
    assert calculate_max_fill_size(50.0, 10.0, 100.0) == 10.0


def test_max_fill_size_config_is_smallest():
    assert calculate_max_fill_size(500.0, 300.0, 100.0) == 100.0


def test_max_fill_size_all_equal():
    assert calculate_max_fill_size(42.0, 42.0, 42.0) == 42.0


# ══════════════════════════════════════════════════════════════
# 3. should_trade 决策测试
# ══════════════════════════════════════════════════════════════

def test_should_trade_positive():
    decision, reason = should_trade(
        yes_ask=0.45, no_ask=0.50,
        fee_buffer=0.002, slippage_buffer=0.002,
        seconds_to_expiry=120.0,
        yes_ask_size=100.0, no_ask_size=200.0,
        configured_max_order_size=100.0
    )
    assert decision is True


def test_should_not_trade_edge_below_threshold():
    decision, reason = should_trade(
        yes_ask=0.52, no_ask=0.50,
        fee_buffer=0.002, slippage_buffer=0.002,
        seconds_to_expiry=120.0,
        yes_ask_size=100.0, no_ask_size=200.0,
        configured_max_order_size=100.0
    )
    assert decision is False
    assert "Net edge" in reason


def test_should_not_trade_near_expiry():
    decision, reason = should_trade(
        yes_ask=0.45, no_ask=0.50,
        fee_buffer=0.002, slippage_buffer=0.002,
        seconds_to_expiry=15.0,
        min_seconds_to_expiry=30.0,
        yes_ask_size=100.0, no_ask_size=200.0,
        configured_max_order_size=100.0
    )
    assert decision is False
    assert "到期" in reason


def test_should_not_trade_fill_size_too_small():
    decision, reason = should_trade(
        yes_ask=0.45, no_ask=0.50,
        fee_buffer=0.002, slippage_buffer=0.002,
        seconds_to_expiry=120.0,
        min_fill_size=10.0,
        yes_ask_size=3.0, no_ask_size=200.0,
        configured_max_order_size=100.0
    )
    assert decision is False
    assert "可执行量" in reason


# ══════════════════════════════════════════════════════════════
# 4. evaluate_after_latency 延迟重检测试
# ══════════════════════════════════════════════════════════════

def test_latency_recheck_full_fill():
    """延迟后双边仍可用且有利润 → full_fill"""
    status, ya, na, size = evaluate_after_latency(
        original_yes_ask=0.45, original_no_ask=0.50,
        new_yes_ask=0.45, new_no_ask=0.50,
        new_yes_ask_size=100.0, new_no_ask_size=200.0,
        fee_buffer=0.002, slippage_buffer=0.002,
        min_fill_size=1.0, configured_max_order_size=100.0
    )
    assert status == FILL_FULL
    assert ya == 0.45
    assert na == 0.50
    assert size == 100.0


def test_latency_recheck_price_moved_still_profitable():
    """延迟后价格微变但仍有利润 → full_fill"""
    status, ya, na, size = evaluate_after_latency(
        original_yes_ask=0.45, original_no_ask=0.50,
        new_yes_ask=0.46, new_no_ask=0.50,
        new_yes_ask_size=80.0, new_no_ask_size=200.0,
        fee_buffer=0.002, slippage_buffer=0.002,
        min_fill_size=1.0, configured_max_order_size=100.0
    )
    assert status == FILL_FULL
    assert ya == 0.46
    assert na == 0.50
    assert size == 80.0


def test_latency_recheck_price_moved_no_longer_profitable():
    """延迟后价格已移动，净利消失 → skipped_after_latency"""
    status, ya, na, size = evaluate_after_latency(
        original_yes_ask=0.45, original_no_ask=0.50,
        new_yes_ask=0.52, new_no_ask=0.50,
        new_yes_ask_size=100.0, new_no_ask_size=200.0,
        fee_buffer=0.002, slippage_buffer=0.002,
        min_fill_size=1.0, configured_max_order_size=100.0
    )
    assert status == FILL_SKIPPED
    assert size == 0.0


def test_latency_recheck_yes_side_gone():
    """延迟后 YES ask 消失 → failed_leg"""
    status, ya, na, size = evaluate_after_latency(
        original_yes_ask=0.45, original_no_ask=0.50,
        new_yes_ask=None, new_no_ask=0.50,
        new_yes_ask_size=0.0, new_no_ask_size=200.0,
        fee_buffer=0.002, slippage_buffer=0.002,
        min_fill_size=1.0, configured_max_order_size=100.0
    )
    assert status == FILL_FAILED_LEG
    assert ya is None
    assert na == 0.50


def test_latency_recheck_no_side_gone():
    """延迟后 NO ask 消失 → failed_leg"""
    status, ya, na, size = evaluate_after_latency(
        original_yes_ask=0.45, original_no_ask=0.50,
        new_yes_ask=0.45, new_no_ask=None,
        new_yes_ask_size=100.0, new_no_ask_size=0.0,
        fee_buffer=0.002, slippage_buffer=0.002,
        min_fill_size=1.0, configured_max_order_size=100.0
    )
    assert status == FILL_FAILED_LEG
    assert ya == 0.45
    assert na is None


def test_latency_recheck_both_sides_gone():
    """延迟后双边都消失 → skipped_after_latency"""
    status, ya, na, size = evaluate_after_latency(
        original_yes_ask=0.45, original_no_ask=0.50,
        new_yes_ask=None, new_no_ask=None,
        new_yes_ask_size=0.0, new_no_ask_size=0.0,
        fee_buffer=0.002, slippage_buffer=0.002,
        min_fill_size=1.0, configured_max_order_size=100.0
    )
    assert status == FILL_SKIPPED
    assert size == 0.0


def test_latency_recheck_size_too_small():
    """延迟后双边都在但量不足 → skipped_after_latency"""
    status, ya, na, size = evaluate_after_latency(
        original_yes_ask=0.45, original_no_ask=0.50,
        new_yes_ask=0.45, new_no_ask=0.50,
        new_yes_ask_size=0.3, new_no_ask_size=0.2,
        fee_buffer=0.002, slippage_buffer=0.002,
        min_fill_size=1.0, configured_max_order_size=100.0
    )
    assert status == FILL_SKIPPED
    assert size == 0.0


# ══════════════════════════════════════════════════════════════
# 5. PaperTrader 集成测试 (含 recheck_fn)
# ══════════════════════════════════════════════════════════════

def test_trader_full_fill_with_recheck():
    """recheck 返回相同行情 → full_fill"""
    trader = PaperTrader(
        initial_balance=1000.0, fee_buffer=0.002, slippage_buffer=0.002,
        latency_ms=0  # 测试中禁用真实等待
    )

    def recheck_same():
        return 0.45, 100.0, 0.50, 200.0

    trade = trader.evaluate_and_trade(
        market_id="m1", yes_ask=0.45, no_ask=0.50,
        yes_ask_size=100.0, no_ask_size=200.0,
        seconds_to_expiry=120.0, recheck_fn=recheck_same
    )
    assert trade is not None
    assert trade["fill_status"] == FILL_FULL
    assert trade["size"] == 100.0
    assert trade["net_edge"] == pytest.approx(0.046)
    assert trader.balance < 1000.0


def test_trader_failed_leg_with_recheck():
    """recheck 返回 YES 侧消失 → failed_leg，不消耗余额"""
    trader = PaperTrader(
        initial_balance=1000.0, fee_buffer=0.002, slippage_buffer=0.002,
        latency_ms=0
    )

    def recheck_yes_gone():
        return None, 0.0, 0.50, 200.0

    trade = trader.evaluate_and_trade(
        market_id="m2", yes_ask=0.45, no_ask=0.50,
        yes_ask_size=100.0, no_ask_size=200.0,
        seconds_to_expiry=120.0, recheck_fn=recheck_yes_gone
    )
    assert trade is not None
    assert trade["fill_status"] == FILL_FAILED_LEG
    assert trade["size"] == 0.0
    assert trader.balance == 1000.0  # 余额不变
    assert trader.failed_leg_count == 1


def test_trader_skipped_after_latency_price_moved():
    """recheck 返回已无利润的价格 → skipped_after_latency"""
    trader = PaperTrader(
        initial_balance=1000.0, fee_buffer=0.002, slippage_buffer=0.002,
        latency_ms=0
    )

    def recheck_price_moved():
        return 0.52, 100.0, 0.50, 200.0

    trade = trader.evaluate_and_trade(
        market_id="m3", yes_ask=0.45, no_ask=0.50,
        yes_ask_size=100.0, no_ask_size=200.0,
        seconds_to_expiry=120.0, recheck_fn=recheck_price_moved
    )
    assert trade is not None
    assert trade["fill_status"] == FILL_SKIPPED
    assert trade["size"] == 0.0
    assert trader.balance == 1000.0
    assert trader.opportunities_missed == 1


def test_trader_recheck_updated_prices_used():
    """recheck 返回新价格但仍有利润 → 使用新价格计算"""
    trader = PaperTrader(
        initial_balance=1000.0, fee_buffer=0.002, slippage_buffer=0.002,
        latency_ms=0
    )

    def recheck_new_prices():
        return 0.46, 80.0, 0.49, 200.0

    trade = trader.evaluate_and_trade(
        market_id="m4", yes_ask=0.45, no_ask=0.50,
        yes_ask_size=100.0, no_ask_size=200.0,
        seconds_to_expiry=120.0, recheck_fn=recheck_new_prices
    )
    assert trade is not None
    assert trade["fill_status"] == FILL_FULL
    assert trade["yes_price"] == 0.46
    assert trade["no_price"] == 0.49
    # gross_edge = 1 - (0.46 + 0.49) = 0.05
    assert trade["gross_edge"] == pytest.approx(0.05)
    assert trade["size"] == 80.0  # min(80, 200, 100)


# ══════════════════════════════════════════════════════════════
# 6. Metrics 跟踪测试
# ══════════════════════════════════════════════════════════════

def test_metrics_tracking():
    """验证多笔交易后的指标计算"""
    trader = PaperTrader(
        initial_balance=1000.0, fee_buffer=0.002, slippage_buffer=0.002,
        max_order_size=50.0, latency_ms=0
    )

    # 第一笔: full_fill
    trade1 = trader.evaluate_and_trade(
        market_id="m1", yes_ask=0.45, no_ask=0.50,
        yes_ask_size=100.0, no_ask_size=200.0,
        seconds_to_expiry=120.0
    )
    assert trade1 is not None
    assert trade1["fill_status"] == FILL_FULL

    # 第二笔: failed_leg
    def recheck_fail():
        return None, 0.0, 0.50, 200.0
    trade2 = trader.evaluate_and_trade(
        market_id="m2", yes_ask=0.45, no_ask=0.50,
        yes_ask_size=100.0, no_ask_size=200.0,
        seconds_to_expiry=120.0, recheck_fn=recheck_fail
    )
    assert trade2 is not None
    assert trade2["fill_status"] == FILL_FAILED_LEG

    metrics = trader.get_metrics()
    assert metrics["full_fill_count"] == 1
    assert metrics["failed_leg_count"] == 1
    assert metrics["opportunities_detected"] == 2
    assert metrics["opportunities_missed"] == 1
    assert metrics["net_pnl"] > 0
    assert metrics["latency_ms"] == 0
    assert metrics["capital_utilization"] > 0


def test_max_drawdown_tracking():
    """验证最大回撤在余额下降时被正确记录"""
    trader = PaperTrader(
        initial_balance=100.0, fee_buffer=0.002, slippage_buffer=0.002,
        max_order_size=50.0, latency_ms=0
    )
    # 执行一笔交易会花费 (0.45+0.50)*50 = 47.5，余额变为 52.5
    trade = trader.evaluate_and_trade(
        market_id="m1", yes_ask=0.45, no_ask=0.50,
        yes_ask_size=100.0, no_ask_size=200.0,
        seconds_to_expiry=120.0
    )
    assert trade is not None
    assert trader.max_drawdown == pytest.approx(100.0 - 52.5)


# ══════════════════════════════════════════════════════════════
# 7. 兼容旧接口测试 (保留)
# ══════════════════════════════════════════════════════════════

def test_paper_trader_initial_state():
    trader = PaperTrader(initial_balance=100.0)
    assert trader.balance == 100.0
    assert trader.dry_run is True
    assert len(trader.trade_history) == 0


def test_paper_trader_buy_sell():
    trader = PaperTrader(initial_balance=100.0)

    trade = trader.place_mock_order("YES_BTC", "buy", 0.5, 10)
    assert trade is not None
    assert trader.balance == 95.0
    assert trader.positions["YES_BTC"] == 10

    trade_sell = trader.place_mock_order("YES_BTC", "sell", 0.6, 5)
    assert trade_sell is not None
    assert trader.balance == 98.0
    assert trader.positions["YES_BTC"] == 5


def test_paper_trader_insufficient_balance():
    trader = PaperTrader(initial_balance=10.0)
    trade = trader.place_mock_order("YES_BTC", "buy", 0.5, 30)
    assert trade is None
    assert trader.balance == 10.0


# ══════════════════════════════════════════════════════════════
# 8. SQLite 持久化测试 (含 fill_status)
# ══════════════════════════════════════════════════════════════

def test_paper_trade_saved_to_sqlite_with_fill_status():
    """验证含 fill_status 的模拟交易记录正确写入 paper_trades 表"""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "test_paper.db")
        storage = StorageManager(db_path=db_path)

        trade_data = {
            "timestamp": 1779258000000,
            "market_id": "m_test_sqlite",
            "yes_price": 0.45,
            "no_price": 0.50,
            "size": 80.0,
            "gross_edge": 0.05,
            "net_edge": 0.046,
            "estimated_fee": 0.16,
            "estimated_slippage": 0.16,
            "expected_profit": 3.68,
            "seconds_to_expiry": 120.0,
            "fill_status": "full_fill"
        }
        success = storage.save_paper_trade(trade_data)
        assert success is True

        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM paper_trades WHERE market_id = ?", ("m_test_sqlite",))
        row = cursor.fetchone()
        assert row is not None
        assert row["yes_price"] == 0.45
        assert row["no_price"] == 0.50
        assert row["size"] == 80.0
        assert row["expected_profit"] == pytest.approx(3.68)
        assert row["fill_status"] == "full_fill"
        conn.close()


def test_paper_trade_failed_leg_saved():
    """验证 failed_leg 状态的交易正确存储"""
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "test_failed.db")
        storage = StorageManager(db_path=db_path)

        trade_data = {
            "timestamp": 1779258001000,
            "market_id": "m_failed",
            "yes_price": 0.45,
            "no_price": 0.50,
            "size": 0.0,
            "gross_edge": 0.0,
            "net_edge": 0.0,
            "estimated_fee": 0.0,
            "estimated_slippage": 0.0,
            "expected_profit": 0.0,
            "seconds_to_expiry": 120.0,
            "fill_status": "failed_leg"
        }
        success = storage.save_paper_trade(trade_data)
        assert success is True

        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT fill_status FROM paper_trades WHERE market_id = ?", ("m_failed",))
        row = cursor.fetchone()
        assert row["fill_status"] == "failed_leg"
        conn.close()
