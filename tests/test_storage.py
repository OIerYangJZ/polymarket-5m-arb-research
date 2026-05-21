import os
import pytest
import sqlite3
import tempfile
import time
from pathlib import Path
from src.storage import StorageManager

def test_sqlite_db_initialization():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "test_polymarket.db"
        
        # 创建 StorageManager 应该会自动初始化表结构
        storage = StorageManager(db_path=str(db_file))
        assert db_file.exists()
        
        # 验证三个表已经存在
        conn = sqlite3.connect(str(db_file))
        cursor = conn.cursor()
        
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
        tables = [row[0] for row in cursor.fetchall()]
        
        assert "markets" in tables
        assert "orderbook_snapshots" in tables
        assert "detected_opportunities" in tables
        
        conn.close()

def test_sqlite_inserts():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "test_polymarket.db"
        storage = StorageManager(db_path=str(db_file))
        
        # 1. 测试 save_market
        market_payload = {
            "market_id": "0xmarket_test",
            "slug": "btc-updown-5m-test",
            "asset": "BTC",
            "condition_id": "0xcondition_test",
            "yes_token_id": "yes_token_123",
            "no_token_id": "no_token_123",
            "start_time": 1779257400,
            "end_time": 1779257700,
            "status": "active"
        }
        success_m = storage.save_market(market_payload)
        assert success_m is True
        
        # 2. 测试 save_orderbook_snapshot
        snapshot_payload = {
            "market_id": "0xmarket_test",
            "timestamp": 1779257400500,
            "yes_best_bid": 0.49,
            "yes_best_ask": 0.50,
            "yes_best_ask_size": 1000.0,
            "no_best_bid": 0.49,
            "no_best_ask": 0.51,
            "no_best_ask_size": 500.0,
            "gross_sum": 1.01,
            "gross_edge": -0.01,
            "raw_json": '{"asks": [], "bids": []}'
        }
        success_o = storage.save_orderbook_snapshot(snapshot_payload)
        assert success_o is True
        
        # 3. 测试 save_opportunity
        opp_payload = {
            "market_id": "0xmarket_test",
            "timestamp": 1779257400600,
            "yes_ask": 0.45,
            "no_ask": 0.50,
            "gross_sum": 0.95,
            "gross_edge": 0.05,
            "max_fill_size": 250.0,
            "estimated_fee": 0.001,
            "estimated_slippage": 0.005,
            "net_edge": 0.044,
            "seconds_to_expiry": 180.0,
            "notes": "test opportunity detected"
        }
        success_opp = storage.save_opportunity(opp_payload)
        assert success_opp is True
        
        # 4. 连表查询验证写入精度和内容
        conn = sqlite3.connect(str(db_file))
        cursor = conn.cursor()
        
        # 验证 market
        cursor.execute("SELECT slug, asset, yes_token_id FROM markets WHERE market_id=?", ("0xmarket_test",))
        m_row = cursor.fetchone()
        assert m_row is not None
        assert m_row[0] == "btc-updown-5m-test"
        assert m_row[1] == "BTC"
        assert m_row[2] == "yes_token_123"
        
        # 验证 orderbook
        cursor.execute("SELECT gross_sum, gross_edge FROM orderbook_snapshots WHERE market_id=?", ("0xmarket_test",))
        o_row = cursor.fetchone()
        assert o_row is not None
        assert o_row[0] == 1.01
        assert o_row[1] == -0.01
        
        # 验证 opportunity
        cursor.execute("SELECT net_edge, seconds_to_expiry, notes FROM detected_opportunities WHERE market_id=?", ("0xmarket_test",))
        opp_row = cursor.fetchone()
        assert opp_row is not None
        assert opp_row[0] == 0.044
        assert opp_row[1] == 180.0
        assert opp_row[2] == "test opportunity detected"
        
        conn.close()


def test_sqlite_live_trades():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "test_polymarket.db"
        storage = StorageManager(db_path=str(db_file))
        
        # 1. 验证 live_trades 存在
        conn = sqlite3.connect(str(db_file))
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='live_trades';")
        assert cursor.fetchone() is not None
        conn.close()

        # 2. 测试 save_live_trade 和 get_daily_realized_loss
        now_ms = int(time.time() * 1000)
        
        # 盈利交易 (realized_pnl = +1.50)
        storage.save_live_trade({
            "timestamp": now_ms - 1000,
            "market_id": "market_1",
            "yes_price": 0.45,
            "no_price": 0.50,
            "size": 10.0,
            "gross_edge": 0.05,
            "net_edge": 0.04,
            "estimated_fee": 0.05,
            "estimated_slippage": 0.05,
            "realized_pnl": 1.50,
            "seconds_to_expiry": 100.0,
            "status": "filled",
            "order_ids": '["id1", "id2"]'
        })
        
        # 亏损交易 1 (realized_pnl = -2.50)
        storage.save_live_trade({
            "timestamp": now_ms - 500,
            "market_id": "market_2",
            "yes_price": 0.45,
            "no_price": 0.50,
            "size": 10.0,
            "gross_edge": 0.05,
            "net_edge": 0.04,
            "estimated_fee": 0.05,
            "estimated_slippage": 0.05,
            "realized_pnl": -2.50,
            "seconds_to_expiry": 100.0,
            "status": "filled",
            "order_ids": '["id3", "id4"]'
        })

        # 亏损交易 2 (realized_pnl = -3.50)
        storage.save_live_trade({
            "timestamp": now_ms - 200,
            "market_id": "market_3",
            "yes_price": 0.45,
            "no_price": 0.50,
            "size": 10.0,
            "gross_edge": 0.05,
            "net_edge": 0.04,
            "estimated_fee": 0.05,
            "estimated_slippage": 0.05,
            "realized_pnl": -3.50,
            "seconds_to_expiry": 100.0,
            "status": "filled",
            "order_ids": '["id5", "id6"]'
        })

        # 24小时前亏损交易 (realized_pnl = -10.00, 不应该计入今日亏损)
        storage.save_live_trade({
            "timestamp": now_ms - 25 * 3600 * 1000,
            "market_id": "market_old",
            "yes_price": 0.45,
            "no_price": 0.50,
            "size": 10.0,
            "gross_edge": 0.05,
            "net_edge": 0.04,
            "estimated_fee": 0.05,
            "estimated_slippage": 0.05,
            "realized_pnl": -10.00,
            "seconds_to_expiry": 100.0,
            "status": "filled",
            "order_ids": '["id7", "id8"]'
        })

        # 检查今日累计亏损 (since now_ms - 24 * 3600 * 1000)
        loss = storage.get_daily_realized_loss(now_ms - 24 * 3600 * 1000)
        assert loss == pytest.approx(6.00) # 2.50 + 3.50
