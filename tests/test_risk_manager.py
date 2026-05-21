import os
import tempfile
import pytest
import time
from pathlib import Path
from src.risk_manager import RiskManager
from src.storage import StorageManager
from src.alerts import AlertManager

def test_risk_manager_order_limits():
    # 测试常规限额校验 (单笔限额 10.0，持仓限额 10.0)
    manager = RiskManager(max_position_size_usd=10.0, max_order_size_limit=10.0)
    assert manager.validate_order("YES_BTC", "buy", 0.5, 10) is True  # 5.0 USD
    
    # 单笔限额超限
    manager_low_limit = RiskManager(max_order_size_limit=5.0)
    assert manager_low_limit.validate_order("YES_BTC", "buy", 0.5, 20) is False  # 10.0 USD > 5.0 USD

def test_risk_manager_kill_switch():
    manager = RiskManager()
    assert manager.validate_order("YES_BTC", "buy", 0.5, 2) is True

    # 1. 模拟激活 STOP_TRADING
    Path("STOP_TRADING").touch()
    try:
        assert manager.validate_order("YES_BTC", "buy", 0.5, 2) is False
    finally:
        os.remove("STOP_TRADING")

    # 2. 模拟激活 STOP_TRADING.txt
    Path("STOP_TRADING.txt").touch()
    try:
        assert manager.validate_order("YES_BTC", "buy", 0.5, 2) is False
    finally:
        os.remove("STOP_TRADING.txt")

    assert manager.validate_order("YES_BTC", "buy", 0.5, 2) is True

def test_risk_manager_daily_loss_limit():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "test_risk.db"
        storage = StorageManager(db_path=str(db_file))
        
        # 单日损失限额设为 5.0 USD
        manager = RiskManager(max_daily_loss_limit=5.0, storage=storage)
        
        # 此时没有亏损，验证通过
        assert manager.validate_order("YES_BTC", "buy", 0.5, 2) is True

        # 录入亏损交易 4.0 USD
        now_ms = int(time.time() * 1000)
        storage.save_live_trade({
            "timestamp": now_ms,
            "market_id": "m1",
            "yes_price": 0.45,
            "no_price": 0.50,
            "size": 10.0,
            "gross_edge": 0.05,
            "net_edge": 0.04,
            "estimated_fee": 0.05,
            "estimated_slippage": 0.05,
            "realized_pnl": -4.00,
            "seconds_to_expiry": 100.0,
            "status": "filled",
            "order_ids": '[]'
        })
        
        # 累计亏损 4.0 < 5.0 限额，验证通过
        assert manager.validate_order("YES_BTC", "buy", 0.5, 2) is True

        # 录入亏损交易 2.0 USD (累计 6.0 USD)
        storage.save_live_trade({
            "timestamp": now_ms,
            "market_id": "m2",
            "yes_price": 0.45,
            "no_price": 0.50,
            "size": 10.0,
            "gross_edge": 0.05,
            "net_edge": 0.04,
            "estimated_fee": 0.05,
            "estimated_slippage": 0.05,
            "realized_pnl": -2.00,
            "seconds_to_expiry": 100.0,
            "status": "filled",
            "order_ids": '[]'
        })

        # 累计亏损 6.0 >= 5.0 限额，验证拒绝
        assert manager.validate_order("YES_BTC", "buy", 0.5, 2) is False

def test_risk_manager_market_size_limit():
    # 测试单市场限额
    manager = RiskManager(max_order_size_per_market=5.0)
    # 2.5 USD 通过
    assert manager.validate_order("YES_BTC", "buy", 0.5, 5.0) is True
    # 6.0 USD 拒绝
    assert manager.validate_order("YES_BTC", "buy", 0.5, 12.0) is False

def test_risk_manager_open_exposure_limit():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "test_exposure.db"
        storage = StorageManager(db_path=str(db_file))
        
        manager = RiskManager(max_total_open_exposure=20.0, storage=storage)
        assert manager.validate_order("YES_BTC", "buy", 0.5, 10.0) is True # 5.0 USD
        
        # 保存一个活跃持仓，价值 18.0 USD
        now_ms = int(time.time() * 1000)
        storage.save_live_trade({
            "timestamp": now_ms,
            "market_id": "m_exp",
            "yes_price": 0.45,
            "no_price": 0.45,
            "size": 20.0,
            "gross_edge": 0.1,
            "net_edge": 0.08,
            "estimated_fee": 0.0,
            "estimated_slippage": 0.0,
            "realized_pnl": 0.0,
            "seconds_to_expiry": 300.0, # 未到期
            "status": "dry_run_filled",
            "order_ids": '[]'
        })
        
        # 此时敞口为 18.0，添加 5.0 USD 的订单将超过 20.0 限制，应拒绝
        assert manager.validate_order("YES_BTC", "buy", 0.5, 10.0) is False

def test_risk_manager_failed_leg_limit():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "test_failed_leg.db"
        storage = StorageManager(db_path=str(db_file))
        
        manager = RiskManager(max_failed_leg_count_per_hour=2, storage=storage)
        assert manager.validate_order("YES_BTC", "buy", 0.5, 2.0) is True
        
        # 保存两个一小时内的单腿失败记录
        now_ms = int(time.time() * 1000)
        storage.save_live_trade({
            "timestamp": now_ms,
            "market_id": "m_fail1",
            "yes_price": 0.5,
            "no_price": 0.5,
            "size": 1.0,
            "gross_edge": 0.0,
            "net_edge": 0.0,
            "estimated_fee": 0.0,
            "estimated_slippage": 0.0,
            "realized_pnl": 0.0,
            "seconds_to_expiry": 300.0,
            "status": "failed_leg",
            "order_ids": '[]'
        })
        storage.save_live_trade({
            "timestamp": now_ms,
            "market_id": "m_fail2",
            "yes_price": 0.5,
            "no_price": 0.5,
            "size": 1.0,
            "gross_edge": 0.0,
            "net_edge": 0.0,
            "estimated_fee": 0.0,
            "estimated_slippage": 0.0,
            "realized_pnl": 0.0,
            "seconds_to_expiry": 300.0,
            "status": "failed_leg",
            "order_ids": '[]'
        })
        
        # 过去1小时内已有 2 次单腿失败，达到限制，验证应拒绝
        assert manager.validate_order("YES_BTC", "buy", 0.5, 2.0) is False

def test_risk_manager_websocket_check():
    manager = RiskManager()
    assert manager.validate_order("YES_BTC", "buy", 0.5, 2.0) is True
    
    # 模拟 WebSocket 断开
    manager.set_websocket_status(False)
    assert manager.validate_order("YES_BTC", "buy", 0.5, 2.0) is False

def test_risk_manager_staleness_check():
    manager = RiskManager()
    now = time.time()
    # 1秒延迟：通过
    assert manager.validate_order("YES_BTC", "buy", 0.5, 2.0, book_timestamp=now - 1.0) is True
    # 3秒延迟：拒绝
    assert manager.validate_order("YES_BTC", "buy", 0.5, 2.0, book_timestamp=now - 3.0) is False

def test_risk_manager_expiry_check():
    manager = RiskManager()
    # 40秒到期：通过
    assert manager.validate_order("YES_BTC", "buy", 0.5, 2.0, seconds_to_expiry=40.0) is True
    # 20秒到期：拒绝
    assert manager.validate_order("YES_BTC", "buy", 0.5, 2.0, seconds_to_expiry=20.0) is False

def test_risk_manager_wallet_balance_check():
    manager = RiskManager(min_wallet_balance_threshold=20.0)
    # 余额 100.0 (默认)：通过
    assert manager.validate_order("YES_BTC", "buy", 0.5, 2.0) is True
    
    # 余额不足：拒绝
    manager.update_wallet_balance(15.0)
    assert manager.validate_order("YES_BTC", "buy", 0.5, 2.0) is False


