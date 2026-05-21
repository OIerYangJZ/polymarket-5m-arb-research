import pytest
from src.config import Config
from src.live_trader import LiveTrader

def test_config_default_dry_run():
    # 验证在没有任何环境配置或配置文件缺失情况下，Config 依然默认 dry_run 为 True
    cfg = Config(config_path="non_existent_config.yaml")
    assert cfg.is_dry_run() is True

def test_live_trader_safety_block():
    # 验证 LiveTrader 会在 dry_run=True 下调用 _submit_clob_order 强行抛出 RuntimeError 以防提交真实订单
    trader = LiveTrader(dry_run=True)
    with pytest.raises(RuntimeError) as excinfo:
        trader._submit_clob_order(token_id="YES_BTC", price=0.5, size=10, side="buy")
    assert "安全警报" in str(excinfo.value)
    assert "真实 CLOB 订单" in str(excinfo.value)
