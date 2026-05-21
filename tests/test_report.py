import os
import pytest
import sqlite3
import tempfile
from pathlib import Path
from src.report import generate_report, percentile
from src.storage import StorageManager


def test_percentile_basic():
    data = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert percentile(data, 0) == 1.0
    assert percentile(data, 50) == 3.0
    assert percentile(data, 100) == 5.0


def test_percentile_empty():
    assert percentile([], 50) == 0.0


def test_report_generation_with_synthetic_data():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "test_report.db")
        output_path = str(Path(tmpdir) / "test_report.md")

        storage = StorageManager(db_path=db_path)

        # 插入两个市场（一个 BTC 一个 ETH）
        storage.save_market({
            "market_id": "m_btc_1",
            "slug": "btc-updown-5m-1000000",
            "asset": "BTC",
            "condition_id": "cond_btc_1",
            "yes_token_id": "yes_btc_1",
            "no_token_id": "no_btc_1",
            "start_time": 1000000,
            "end_time": 1000300,
            "status": "active"
        })
        storage.save_market({
            "market_id": "m_eth_1",
            "slug": "eth-updown-5m-1000000",
            "asset": "ETH",
            "condition_id": "cond_eth_1",
            "yes_token_id": "yes_eth_1",
            "no_token_id": "no_eth_1",
            "start_time": 1000000,
            "end_time": 1000300,
            "status": "active"
        })

        # 插入快照数据
        for i in range(10):
            storage.save_orderbook_snapshot({
                "market_id": "m_btc_1",
                "timestamp": 1000000000 + i * 5000,
                "yes_best_bid": 0.48,
                "yes_best_ask": 0.50,
                "yes_best_ask_size": 100.0,
                "no_best_bid": 0.48,
                "no_best_ask": 0.51,
                "no_best_ask_size": 200.0,
                "gross_sum": 1.01,
                "gross_edge": -0.01,
                "raw_json": "{}"
            })

        # 插入有套利的快照
        storage.save_orderbook_snapshot({
            "market_id": "m_btc_1",
            "timestamp": 1000060000,
            "yes_best_bid": 0.45,
            "yes_best_ask": 0.46,
            "yes_best_ask_size": 50.0,
            "no_best_bid": 0.50,
            "no_best_ask": 0.51,
            "no_best_ask_size": 80.0,
            "gross_sum": 0.97,
            "gross_edge": 0.03,
            "raw_json": "{}"
        })

        # 插入套利机会（含多种 edge / size / expiry 组合）
        opportunities = [
            {"market_id": "m_btc_1", "timestamp": 1000001000, "yes_ask": 0.46, "no_ask": 0.51,
             "gross_sum": 0.97, "gross_edge": 0.03, "max_fill_size": 50.0,
             "estimated_fee": 0.001, "estimated_slippage": 0.002, "net_edge": 0.027,
             "seconds_to_expiry": 120.0, "notes": "good opportunity"},
            {"market_id": "m_btc_1", "timestamp": 1000002000, "yes_ask": 0.48, "no_ask": 0.50,
             "gross_sum": 0.98, "gross_edge": 0.02, "max_fill_size": 5.0,
             "estimated_fee": 0.001, "estimated_slippage": 0.002, "net_edge": 0.017,
             "seconds_to_expiry": 15.0, "notes": "tiny + near expiry"},
            {"market_id": "m_eth_1", "timestamp": 1000003000, "yes_ask": 0.49, "no_ask": 0.50,
             "gross_sum": 0.99, "gross_edge": 0.01, "max_fill_size": 200.0,
             "estimated_fee": 0.001, "estimated_slippage": 0.002, "net_edge": 0.007,
             "seconds_to_expiry": 200.0, "notes": "eth opp"},
            {"market_id": "m_btc_1", "timestamp": 1000004000, "yes_ask": 0.495, "no_ask": 0.502,
             "gross_sum": 0.997, "gross_edge": 0.003, "max_fill_size": 300.0,
             "estimated_fee": 0.001, "estimated_slippage": 0.002, "net_edge": 0.0,
             "seconds_to_expiry": 60.0, "notes": "edge below cost"},
        ]
        for opp in opportunities:
            storage.save_opportunity(opp)

        # 生成报告
        generate_report(db_path, output_path)

        # 验证报告文件存在
        assert Path(output_path).exists()
        content = Path(output_path).read_text(encoding="utf-8")

        # 验证报告内容包含关键章节
        assert "## 1. 数据总览" in content
        assert "## 2. Gross Edge 分布" in content
        assert "## 3. Net Edge 敏感性分析" in content
        assert "## 4. Max Fill Size 分布" in content
        assert "## 5. 套利机会按资产分类" in content
        assert "## 6. 套利机会按到期时间分桶" in content
        assert "## 7." in content  # 假机会预警
        assert "## 8. 研究结论与下一步建议" in content

        # 验证具体数据点出现
        assert "快照总数 | 11" in content      # 10 正常 + 1 有套利
        assert "套利机会总数 | 4" in content
        assert "BTC" in content
        assert "ETH" in content

        # 验证假机会预警被触发
        assert "挂单量过小" in content  # max_fill_size=5 < 10
        assert "即将到期" in content    # seconds_to_expiry=15 < 30


def test_report_generation_empty_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = str(Path(tmpdir) / "empty.db")
        output_path = str(Path(tmpdir) / "empty_report.md")

        # 空数据库（只有表结构，无数据）
        storage = StorageManager(db_path=db_path)

        generate_report(db_path, output_path)

        assert Path(output_path).exists()
        content = Path(output_path).read_text(encoding="utf-8")

        # 验证空数据路径的友好提示
        assert "快照总数 | 0" in content
        assert "套利机会总数 | 0" in content
        assert "暂无检测到的套利机会" in content
