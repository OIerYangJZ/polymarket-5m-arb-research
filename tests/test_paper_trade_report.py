import os
import pytest
import sqlite3
import tempfile
from pathlib import Path
from src.paper_trade_report import generate_paper_trading_report
from src.storage import StorageManager


def test_paper_trade_report_generation_with_data():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "test_paper.db")
        output_path = str(Path(tmpdir) / "test_paper_report.md")

        storage = StorageManager(db_path=db_path)

        # 插入模拟市场
        storage.save_market({
            "market_id": "m1",
            "slug": "btc-updown-5m-100000",
            "asset": "BTC",
            "condition_id": "c1",
            "yes_token_id": "y1",
            "no_token_id": "n1",
            "start_time": 100000,
            "end_time": 100300,
            "status": "active",
            "created_at": 100000
        })
        storage.save_market({
            "market_id": "m2",
            "slug": "eth-updown-5m-100000",
            "asset": "ETH",
            "condition_id": "c2",
            "yes_token_id": "y2",
            "no_token_id": "n2",
            "start_time": 100000,
            "end_time": 100300,
            "status": "active",
            "created_at": 100000
        })

        # 插入模拟交易记录
        # 1. full_fill (BTC)
        storage.save_paper_trade({
            "timestamp": 1000001000,
            "market_id": "m1",
            "yes_price": 0.45,
            "no_price": 0.50,
            "size": 50.0,
            "gross_edge": 0.05,
            "net_edge": 0.046,
            "estimated_fee": 0.10,
            "estimated_slippage": 0.10,
            "expected_profit": 2.30,
            "seconds_to_expiry": 150.0,
            "fill_status": "full_fill",
            "latency_ms": 100.0
        })
        
        # 2. partial_fill (ETH)
        storage.save_paper_trade({
            "timestamp": 1000002000,
            "market_id": "m2",
            "yes_price": 0.46,
            "no_price": 0.49,
            "size": 30.0,
            "gross_edge": 0.05,
            "net_edge": 0.046,
            "estimated_fee": 0.06,
            "estimated_slippage": 0.06,
            "expected_profit": 1.38,
            "seconds_to_expiry": 200.0,
            "fill_status": "partial_fill",
            "latency_ms": 250.0
        })

        # 3. failed_leg
        storage.save_paper_trade({
            "timestamp": 1000003000,
            "market_id": "m1",
            "yes_price": 0.45,
            "no_price": 0.50,
            "size": 0.0,
            "gross_edge": 0.0,
            "net_edge": 0.0,
            "estimated_fee": 0.0,
            "estimated_slippage": 0.0,
            "expected_profit": 0.0,
            "seconds_to_expiry": 100.0,
            "fill_status": "failed_leg",
            "latency_ms": 500.0
        })

        # 4. skipped_after_latency
        storage.save_paper_trade({
            "timestamp": 1000004000,
            "market_id": "m1",
            "yes_price": 0.45,
            "no_price": 0.50,
            "size": 0.0,
            "gross_edge": 0.0,
            "net_edge": 0.0,
            "estimated_fee": 0.0,
            "estimated_slippage": 0.0,
            "expected_profit": 0.0,
            "seconds_to_expiry": 80.0,
            "fill_status": "skipped_after_latency",
            "latency_ms": 1000.0
        })

        # 生成报告
        generate_paper_trading_report(db_path, output_path)

        assert Path(output_path).exists()
        content = Path(output_path).read_text(encoding="utf-8")

        # 验证包含的关键元素与章节
        assert "Polymarket 5分钟 BTC/ETH 套利模拟交易分析报告" in content
        assert "## 1. 最终推荐结论" in content
        assert "## 2. 模拟交易总览" in content
        assert "## 3. PnL 收益分布" in content
        assert "## 4. 套利空间 Edge 分析" in content
        assert "## 5. 延迟假设敏感性分析" in content
        assert "## 6. 按资产分类统计" in content
        assert "## 7. 摩擦成本敏感性分析" in content
        assert "## 8. 结论与改进建议" in content

        # 验证指标与分类数据正确呈现
        assert "完全成交 (Full Fills) | 1" in content
        assert "部分成交 (Partial Fills) | 1" in content
        assert "单腿失败 (Failed Legs) | 1" in content
        assert "延迟后跳过 (Skipped) | 1" in content
        assert "BTC" in content
        assert "ETH" in content
        assert "100ms" in content
        assert "250ms" in content
        assert "500ms" in content
        assert "1000ms" in content


def test_paper_trade_report_generation_empty_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "empty.db")
        output_path = str(Path(tmpdir) / "empty_report.md")

        # 只有表结构但没有任何数据
        storage = StorageManager(db_path=db_path)

        generate_paper_trading_report(db_path, output_path)

        assert Path(output_path).exists()
        content = Path(output_path).read_text(encoding="utf-8")
        assert "评估套利机会总数 | 0" in content
        assert "暂无成交的模拟交易数据" in content
        assert "CONTINUE_OBSERVING" in content
