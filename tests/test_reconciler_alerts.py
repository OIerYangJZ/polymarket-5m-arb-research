import tempfile
import pytest
from pathlib import Path
from src.alerts import AlertManager
from src.reconciler import Reconciler
from src.storage import StorageManager
from src.config import config

def test_alert_manager_logging():
    alert_mgr = AlertManager()
    
    # 触发各种类型的告警
    alert_mgr.send_alert("WARNING", "Test warning alert")
    assert len(alert_mgr.sent_alerts) == 1
    assert alert_mgr.sent_alerts[0]["level"] == "WARNING"
    assert "Test warning alert" in alert_mgr.sent_alerts[0]["message"]
    
    alert_mgr.send_order_alert({
        "market_id": "test_m",
        "yes_price": 0.5,
        "no_price": 0.5,
        "size": 10,
        "expected_profit": 0.1,
        "status": "dry_run_filled"
    })
    assert len(alert_mgr.sent_alerts) == 2
    assert "New Order Submitted" in alert_mgr.sent_alerts[1]["message"]
    
    alert_mgr.send_failed_leg_alert("test_m", "No liquidity")
    assert len(alert_mgr.sent_alerts) == 3
    assert "FAILED LEG" in alert_mgr.sent_alerts[2]["message"]
    
    alert_mgr.send_kill_switch_alert("Emergency manual halt")
    assert len(alert_mgr.sent_alerts) == 4
    assert "KILL SWITCH" in alert_mgr.sent_alerts[3]["message"]
    
    alert_mgr.send_mismatch_alert({"pos": 10}, {"pos": 0})
    assert len(alert_mgr.sent_alerts) == 5
    assert "RECONCILIATION MISMATCH" in alert_mgr.sent_alerts[4]["message"]

def test_reconciler_flow():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "test_reconcile.db"
        storage = StorageManager(db_path=str(db_file))
        alert_mgr = AlertManager()
        reconciler = Reconciler(storage, alert_mgr)
        
        # 1. 测试旧版余额流水对账
        history = [
            {"side": "buy", "cost": 10.0},
            {"side": "sell", "cost": 15.0}
        ]
        # 100 - 10 + 15 = 105
        assert reconciler.reconcile(100.0, 105.0, history) is True
        assert reconciler.reconcile(100.0, 104.0, history) is False
        assert len(alert_mgr.sent_alerts) == 1  # 产生了一个对账不一致告警
        
        # 2. 测试未结订单对账 (Reconcile open orders)
        # 数据库中无未结订单，实际也无未结订单：应成功
        assert reconciler.reconcile_open_orders([]) is True
        
        # 实际存在 1 个订单，但数据库中无记录：应不一致
        assert reconciler.reconcile_open_orders([{"order_id": "1", "market_id": "m", "size": 1, "price": 0.5}]) is False
        assert len(alert_mgr.sent_alerts) == 2
        
        # 3. 测试持仓对账 (Reconcile positions)
        # 初始化市场数据
        storage.save_market({
            "market_id": "m1",
            "slug": "btc-updown-5m-1700000000",
            "asset": "BTC",
            "condition_id": "c1",
            "yes_token_id": "token_yes_1",
            "no_token_id": "token_no_1",
            "start_time": 1700000000,
            "end_time": 1700000300,
            "status": "active",
            "created_at": 0
        })
        
        # 数据库中没有任何成交持仓
        assert reconciler.reconcile_positions({}) is True
        
        # 数据库中存入一个成交订单 (未过期)
        import time
        now_ms = int(time.time() * 1000)
        storage.save_live_trade({
            "timestamp": now_ms,
            "market_id": "m1",
            "yes_price": 0.5,
            "no_price": 0.5,
            "size": 10.0,
            "gross_edge": 0.0,
            "net_edge": 0.0,
            "estimated_fee": 0.0,
            "estimated_slippage": 0.0,
            "realized_pnl": 0.0,
            "seconds_to_expiry": 300.0, # 确保未过期
            "status": "dry_run_filled",
            "order_ids": '["mock_yes_hash", "mock_no_hash"]'
        })
        
        # 期望持仓：m1 的 yes_token_id & no_token_id 应该各为 10.0
        # 如果传入持仓匹配：通过
        actual_pos = {
            "token_yes_1": 10.0,
            "token_no_1": 10.0
        }
        assert reconciler.reconcile_positions(actual_pos) is True
        
        # 如果传入持仓为空/不匹配：失败并产生告警
        assert reconciler.reconcile_positions({}) is False
        assert len(alert_mgr.sent_alerts) == 3
