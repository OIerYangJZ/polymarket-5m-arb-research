import os
import sqlite3
import tempfile
import pytest
from unittest.mock import MagicMock, patch
from src.config import Config
from src.live_trader import LiveTrader
from src.storage import StorageManager

def test_dry_run_default():
    # 1. 验证 DRY_RUN 默认开启为 True
    cfg = Config("non_existent_config.yaml")
    assert cfg.is_dry_run() is True
    
    # 2. 验证在 DRY_RUN=True 下初始化 LiveTrader 不会报错且不会加载/校验密钥
    trader = LiveTrader(config=cfg)
    assert trader.account is None
    assert trader.address is None

def test_dry_run_prevents_real_submission():
    # 验证在 DRY_RUN=True 下，即便提供了 EXECUTE 确认，也不会执行任何真实的 CLOB 提交方法
    cfg = Config("non_existent_config.yaml")
    assert cfg.is_dry_run() is True
    
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = os.path.join(tmpdir, "test.db")
        storage = StorageManager(db_file)
        
        trader = LiveTrader(config=cfg, storage=storage)
        
        market_info = {
            "market_id": "0xmarket_test",
            "slug": "btc-5m-test",
            "yes_token_id": "0xyes",
            "no_token_id": "0xno",
            "seconds_to_expiry": 100.0
        }
        
        # Mock _submit_clob_order 以确保它完全没有被调用
        trader._submit_clob_order = MagicMock()
        
        # 模拟用户输入 EXECUTE
        with patch("builtins.input", return_value="EXECUTE"):
            success = trader.place_arbitrage_orders(market_info, 0.45, 0.50, 10.0, 0.50)
            
        assert success is True
        # 确保没有调用实盘提交方法
        trader._submit_clob_order.assert_not_called()
        
        # 验证数据库中新增了一条状态为 dry_run_filled 的交易记录
        conn = sqlite3.connect(db_file)
        cursor = conn.cursor()
        cursor.execute("SELECT status, realized_pnl FROM live_trades")
        row = cursor.fetchone()
        assert row is not None
        assert row[0] == "dry_run_filled"
        assert row[1] == 0.50
        conn.close()

def test_user_cancel_submission():
    cfg = Config("non_existent_config.yaml")
    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = os.path.join(tmpdir, "test.db")
        storage = StorageManager(db_file)
        trader = LiveTrader(config=cfg, storage=storage)
        
        market_info = {
            "market_id": "0xmarket_test",
            "slug": "btc-5m-test",
            "yes_token_id": "0xyes",
            "no_token_id": "0xno",
            "seconds_to_expiry": 100.0
        }
        
        # 模拟用户输入其他字符 (取消交易)
        with patch("builtins.input", return_value="NO"):
            success = trader.place_arbitrage_orders(market_info, 0.45, 0.50, 10.0, 0.50)
            
        assert success is False
        
        # 验证数据库中没有新增任何交易记录
        conn = sqlite3.connect(db_file)
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM live_trades")
        assert cursor.fetchone()[0] == 0
        conn.close()

def test_live_mode_credential_validation():
    # 测试在 dry_run=False 时，必须传入完整的 API 证书，否则会报错且不泄露密钥
    cfg = Config("non_existent_config.yaml")
    cfg.dry_run = False
    
    # 模拟没有凭证，会抛出 ValueError
    with pytest.raises(ValueError) as excinfo:
        LiveTrader(config=cfg)
    assert "实盘交易缺少必要的 API 证书" in str(excinfo.value)
    
    # 设置部分凭证
    cfg.private_key = "0x123"
    with pytest.raises(ValueError) as excinfo:
        LiveTrader(config=cfg)
    assert "实盘交易缺少必要的 API 证书" in str(excinfo.value)
