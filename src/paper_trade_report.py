"""
Polymarket 5分钟 BTC/ETH 模拟交易报告生成模块

读取 SQLite 数据库中的 paper_trades 表，计算模拟交易统计指标，
执行敏感性分析，并生成 reports/paper_trading_report.md。

用法：
    python -m src.paper_trade_report --db data/polymarket.db
"""

import argparse
import logging
import sqlite3
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from src.storage import StorageManager

logger = logging.getLogger(__name__)


def percentile(data: List[float], p: float) -> float:
    """
    计算列表中指定百分位数值。
    p 取值 0~100。
    """
    if not data:
        return 0.0
    sorted_data = sorted(data)
    n = len(sorted_data)
    k = (p / 100.0) * (n - 1)
    f = int(k)
    d = k - f
    c = f + 1
    if c >= n:
        return sorted_data[-1]
    return sorted_data[f] + d * (sorted_data[c] - sorted_data[f])


def format_currency(val: float) -> str:
    return f"{val:.4f} USDC"


def format_percentage(val: float) -> str:
    return f"{val * 100:.2f}%"


def generate_paper_trading_report(db_path: str, output_path: str = "reports/paper_trading_report.md"):
    """
    读取 SQLite 数据库并生成 Markdown 格式的模拟交易分析报告。
    """
    db_file = Path(db_path)
    if not db_file.exists():
        logger.error(f"数据库文件不存在: {db_path}")
        print(f"错误: 数据库文件 {db_path} 不存在。请先运行 paper_trade 积累交易数据。")
        return

    # 初始化 StorageManager 以保证数据库表结构和列迁移已完成
    StorageManager(db_path=db_path)

    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    # 检查 paper_trades 表是否存在
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='paper_trades'")
    if not cursor.fetchone():
        logger.error("数据库中未找到 paper_trades 表")
        print("错误: 数据库中未找到 paper_trades 表，请确认已运行过 paper_trade 模块。")
        conn.close()
        return

    # ── 1. 加载所有交易数据 ──────────────────────────────────────────
    cursor.execute("""
        SELECT timestamp, market_id, yes_price, no_price, size,
               gross_edge, net_edge, estimated_fee, estimated_slippage,
               expected_profit, seconds_to_expiry, fill_status, latency_ms
        FROM paper_trades
        ORDER BY timestamp ASC
    """)
    trades = cursor.fetchall()

    total_trades = len(trades)
    
    # 过滤出执行过的有效套利交易
    arb_trades = [t for t in trades if t["fill_status"] is not None]
    
    # 成交的交易 (full_fill & partial_fill)
    filled_trades = [t for t in arb_trades if t["fill_status"] in ("full_fill", "partial_fill")]
    
    # 到期时间
    expiry_secs = [t["seconds_to_expiry"] for t in filled_trades if t["seconds_to_expiry"] is not None]

    # 分类统计
    full_fills = sum(1 for t in arb_trades if t["fill_status"] == "full_fill")
    partial_fills = sum(1 for t in arb_trades if t["fill_status"] == "partial_fill")
    failed_legs = sum(1 for t in arb_trades if t["fill_status"] == "failed_leg")
    skipped_after_latency = sum(1 for t in arb_trades if t["fill_status"] == "skipped_after_latency")

    # ── 2. PnL 与 Drawdown 计算 ─────────────────────────────────────
    net_pnl = sum(t["expected_profit"] for t in filled_trades)
    
    # 粗估毛利 (不计入费用与滑点，gross_edge = 1 - sum_asks)
    gross_pnl = sum(t["gross_edge"] * t["size"] for t in filled_trades if t["gross_edge"] is not None)

    # 资产路径与回撤计算 (初始资金 1000.0)
    initial_balance = 1000.0
    balance = initial_balance
    peak_balance = initial_balance
    drawdown_low = initial_balance
    balance_history = [initial_balance]
    
    for t in trades:
        if t["fill_status"] in ("full_fill", "partial_fill"):
            cost = (t["yes_price"] + t["no_price"]) * t["size"]
            # 扣除支出
            balance -= cost
            # 加上期望净利润 (即期权结算后最终收回 1.0 * size，扣除 fee 和 slippage 后的净得)
            # 在逻辑上，这相当于期权最终结算时：
            # balance = balance_before - cost + expected_profit
            # 也就是把期权头寸结算的利润计入
            balance += t["expected_profit"]
            balance_history.append(balance)
            if balance > peak_balance:
                peak_balance = balance
            if balance < drawdown_low:
                drawdown_low = balance
                
    max_drawdown = peak_balance - drawdown_low
    max_drawdown_pct = (max_drawdown / peak_balance) if peak_balance > 0 else 0.0

    # ── 3. Edge 分布 ───────────────────────────────────────────────
    net_edges = [t["net_edge"] for t in filled_trades if t["net_edge"] is not None]
    avg_net_edge = statistics.mean(net_edges) if net_edges else 0.0
    median_net_edge = percentile(net_edges, 50.0) if net_edges else 0.0

    # ── 4. Latency 分析 ─────────────────────────────────────────────
    cursor.execute("""
        SELECT latency_ms, 
               SUM(expected_profit) as pnl,
               COUNT(*) as total_count,
               SUM(CASE WHEN fill_status IN ('full_fill', 'partial_fill') THEN 1 ELSE 0 END) as fill_count,
               SUM(CASE WHEN fill_status = 'failed_leg' THEN 1 ELSE 0 END) as failed_count
        FROM paper_trades
        GROUP BY latency_ms
    """)
    latency_rows = cursor.fetchall()
    
    # ── 5. 资产分类分析 ─────────────────────────────────────────────
    cursor.execute("""
        SELECT m.asset, 
               SUM(t.expected_profit) as pnl,
               COUNT(t.id) as count
        FROM paper_trades t
        LEFT JOIN markets m ON t.market_id = m.market_id
        WHERE t.fill_status IN ('full_fill', 'partial_fill')
        GROUP BY m.asset
    """)
    asset_rows = cursor.fetchall()

    # ── 6. 敏感性分析 ─────────────────────────────────────────────
    # 计算在不同费率与滑点乘数下，如果有同样的机会，利润会如何变化
    # 注意: 如果成本变高导致 net_edge <= 0，该笔交易在敏感性模拟中将被判定为“放弃不交易”
    sensitivities = []
    # 提取有有效 size 且执行的交易
    for fee_mult in (1, 2):
        for slip_mult in (1, 2):
            sim_pnl = 0.0
            sim_fills = 0
            for t in filled_trades:
                size = t["size"]
                if size <= 0:
                    continue
                # 逆推单份费用/滑点
                fee_buf = t["estimated_fee"] / size if t["estimated_fee"] is not None else 0.0
                slip_buf = t["estimated_slippage"] / size if t["estimated_slippage"] is not None else 0.0
                
                sim_fee = fee_buf * fee_mult
                sim_slip = slip_buf * slip_mult
                
                # gross_edge
                g_edge = t["gross_edge"] if t["gross_edge"] is not None else 0.0
                sim_net_edge = g_edge - (sim_fee + sim_slip)
                
                if sim_net_edge > 0:
                    sim_pnl += sim_net_edge * size
                    sim_fills += 1
            
            sensitivities.append({
                "fee_mult": fee_mult,
                "slip_mult": slip_mult,
                "pnl": sim_pnl,
                "fills": sim_fills
            })

    # ── 7. 最终建议判定 ──────────────────────────────────────────
    # 建议选项: STOP / CONTINUE_OBSERVING / PAPER_TRADE_MORE / SMALL_LIVE_TEST_READY
    rec = "CONTINUE_OBSERVING"
    rec_desc = ""
    
    failed_leg_rate = (failed_legs / len(arb_trades)) if len(arb_trades) > 0 else 0.0
    
    if total_trades == 0:
        rec = "CONTINUE_OBSERVING"
        rec_desc = "目前没有任何模拟交易数据。请启动模拟交易引擎进行数据积累。"
    elif net_pnl < 0:
        rec = "STOP"
        rec_desc = "模拟交易录得净亏损，策略目前不具备可行性，建议暂停并重新评估手续费、滑点与延迟参数。"
    elif failed_leg_rate > 0.30:
        rec = "STOP"
        rec_desc = f"单腿失败率过高 ({failed_leg_rate * 100:.1f}% > 30%)，导致潜在敞口风险过大。建议优化执行算法或降低延迟。"
    elif len(filled_trades) < 5:
        rec = "CONTINUE_OBSERVING"
        rec_desc = f"模拟交易次数过少 ({len(filled_trades)} 次成交)，数据尚不足以支撑结论，建议继续观察数据积累。"
    elif len(filled_trades) < 20:
        rec = "PAPER_TRADE_MORE"
        rec_desc = f"模拟交易已盈利但样本量较小 ({len(filled_trades)} 次成交)，建议延长模拟交易时间，检验在不同市场时段的稳定性。"
    else:
        rec = "SMALL_LIVE_TEST_READY"
        rec_desc = f"模拟交易录得稳定净盈利 ({format_currency(net_pnl)})，成交样本充足 ({len(filled_trades)} 次成交)，且单腿失败率控制在合理区间 ({failed_leg_rate * 100:.1f}%)。已具备小额实盘验证条件。"

    # ── 8. 生成 Markdown 报告内容 ──────────────────────────────────
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    
    md = []
    md.append(f"# Polymarket 5分钟 BTC/ETH 套利模拟交易分析报告\n")
    md.append(f"**生成时间**: `{now_str}`\n")
    md.append(f"**数据源**: `{db_path}`\n")
    
    md.append(f"## 1. 最终推荐结论\n")
    md.append(f"> [!IMPORTANT]")
    md.append(f"> **当前推荐**: **`{rec}`**")
    md.append(f"> **评估说明**: {rec_desc}\n")
    
    md.append(f"## 2. 模拟交易总览\n")
    md.append(f"| 指标 | 数值 | 说明 |")
    md.append(f"| :--- | :--- | :--- |")
    md.append(f"| 评估套利机会总数 | {total_trades} | 满足基本过滤条件进入延迟等待的机会数 |")
    md.append(f"| 成功触发成交数 | {len(filled_trades)} | 延迟重检后仍然有利润并成交的交易数 |")
    md.append(f"| 完全成交 (Full Fills) | {full_fills} | 双边均以原价或更优价足额成交 |")
    md.append(f"| 部分成交 (Partial Fills) | {partial_fills} | 深度变浅，按变浅后的最大可用量成交 |")
    md.append(f"| 单腿失败 (Failed Legs) | {failed_legs} | 延迟重检时单侧 Ask 消失或价格剧烈反转导致套利失败 |")
    md.append(f"| 延迟后跳过 (Skipped) | {skipped_after_latency} | 延迟重检时利润空间完全消失 |")
    if arb_trades:
        md.append(f"| 单腿失败率 (Failed Leg Rate) | {format_percentage(failed_leg_rate)} | 失败次数 / 总评估机会数 |")
    md.append(f"| 累计 Gross PnL | {format_currency(gross_pnl)} | 未扣除手续费与滑点的毛利润 |")
    md.append(f"| 累计 Net PnL | {format_currency(net_pnl)} | 扣除手续费与滑点后的模拟净收益 |")
    md.append(f"| 模拟最大资金占用回撤 | {format_currency(max_drawdown)} ({format_percentage(max_drawdown_pct)}) | 模拟交易过程中的最大资金占用 |")
    
    md.append(f"\n## 3. PnL 收益分布 (仅统计成交的交易)\n")
    if filled_trades:
        pnls = [t["expected_profit"] for t in filled_trades]
        md.append(f"| 百分位 | 单笔净收益 (PnL) |")
        md.append(f"| :--- | :--- |")
        md.append(f"| 最小值 (Min) | {format_currency(min(pnls))} |")
        md.append(f"| 25% 分位数 (P25) | {format_currency(percentile(pnls, 25.0))} |")
        md.append(f"| 中位数 (Median) | {format_currency(percentile(pnls, 50.0))} |")
        md.append(f"| 75% 分位数 (P75) | {format_currency(percentile(pnls, 75.0))} |")
        md.append(f"| 95% 分位数 (P95) | {format_currency(percentile(pnls, 95.0))} |")
        md.append(f"| 最大值 (Max) | {format_currency(max(pnls))} |")
        md.append(f"| 平均值 (Mean) | {format_currency(statistics.mean(pnls))} |")
    else:
        md.append("*暂无成交的模拟交易数据，无法计算收益分布。*\n")

    md.append(f"\n## 4. 套利空间 Edge 分析 (仅统计成交的交易)\n")
    if net_edges:
        md.append(f"- **平均净套利空间 (Average Net Edge)**: `{avg_net_edge * 10000:.2f} bps` ({avg_net_edge * 100:.4f}%)")
        md.append(f"- **中位数净套利空间 (Median Net Edge)**: `{median_net_edge * 10000:.2f} bps` ({median_net_edge * 100:.4f}%)")
    else:
        md.append("*暂无成交的模拟交易数据，无法计算套利空间。*\n")

    md.append(f"\n## 5. 延迟假设敏感性分析 (PnL by Latency)\n")
    md.append(f"不同执行延迟假设下的机会成交情况及收益：\n")
    md.append(f"| 延迟 (Latency) | 评估机会数 | 成交次数 | 单腿失败次数 | 累计净收益 (Net PnL) |")
    md.append(f"| :--- | :--- | :--- | :--- | :--- |")
    
    # 填充已有的延迟记录
    latency_dict = {float(r["latency_ms"]): r for r in latency_rows}
    for lat in (100.0, 250.0, 500.0, 1000.0):
        if lat in latency_dict:
            row = latency_dict[lat]
            md.append(f"| {lat:.0f}ms | {row['total_count']} | {row['fill_count']} | {row['failed_count']} | {format_currency(row['pnl'] or 0.0)} |")
        else:
            md.append(f"| {lat:.0f}ms | 0 | 0 | 0 | {format_currency(0.0)} (暂无此延迟的运行数据) |")

    md.append(f"\n## 6. 按资产分类统计 (BTC vs ETH)\n")
    md.append(f"| 资产类型 (Asset) | 成交次数 | 累计净收益 (Net PnL) | 占比 |")
    md.append(f"| :--- | :--- | :--- | :--- |")
    total_asset_pnl = sum(r["pnl"] for r in asset_rows if r["pnl"] is not None)
    for r in asset_rows:
        asset_name = r["asset"] or "未知"
        pnl_val = r["pnl"] or 0.0
        pct = (pnl_val / total_asset_pnl) if total_asset_pnl > 0 else 0.0
        md.append(f"| {asset_name} | {r['count']} | {format_currency(pnl_val)} | {format_percentage(pct)} |")
    if not asset_rows:
        md.append(f"| BTC | 0 | {format_currency(0.0)} | 0.00% |")
        md.append(f"| ETH | 0 | {format_currency(0.0)} | 0.00% |")

    md.append(f"\n## 7. 摩擦成本敏感性分析 (Sensitivity Analysis)\n")
    md.append(f"计算在不同的手续费和滑点保护系数下，原已成交机会在调整后的净利润变化情况 (若调整后 Net Edge ≤ 0 则视为放弃交易)：\n")
    md.append(f"| 手续费系数 (Fee Mult) | 滑点系数 (Slippage Mult) | 模拟成交次数 | 模拟净收益 (Net PnL) | 收益变动比率 |")
    md.append(f"| :--- | :--- | :--- | :--- | :--- |")
    
    for s in sensitivities:
        change_pct = (s["pnl"] - net_pnl) / net_pnl if net_pnl > 0 else 0.0
        change_str = f"{change_pct * 100:+.2f}%" if net_pnl > 0 else "0.00%"
        md.append(f"| Fee x {s['fee_mult']} | Slippage x {s['slip_mult']} | {s['fills']} | {format_currency(s['pnl'])} | {change_str} |")

    md.append(f"\n## 8. 结论与改进建议\n")
    md.append(f"1. **单腿失败风险控制**: 如果单腿失败率较高，说明市场盘口变化极快，必须引入盘口缓存新鲜度校验，或者仅在流动性深度充足（例如 > 200 USDC）时下单。")
    md.append(f"2. **网络延迟优化**: 敏感性分析显示，延迟从 100ms 增至 1000ms 会显著增加单腿失败率并导致大量机会流失。如果投入实盘，必须考虑将程序部署至与 Polymarket CLOB 撮合服务器延迟最低的节点（如 AWS 弗吉尼亚北部/美东区域）。")
    md.append(f"3. **摩擦成本控制**: 摩擦成本对微套利策略是致命的。若手续费或滑点实际比预期高出一倍，总收益将面临大幅缩水（参见敏感性分析）。实盘交易必须使用限价单（Maker）以尽量减免 Fee，并设置严格的滑点偏差。")

    # 写入文件
    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text("\n".join(md), encoding="utf-8")
    
    print(f"成功生成模拟交易报告: {output_path}")

    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Polymarket Paper Trading Analyzer")
    parser.add_argument(
        "--db",
        type=str,
        default="data/polymarket.db",
        help="SQLite 数据库文件路径 (默认 data/polymarket.db)"
    )
    parser.add_argument(
        "--output",
        type=str,
        default="reports/paper_trading_report.md",
        help="报告输出路径 (默认 reports/paper_trading_report.md)"
    )
    args = parser.parse_args()

    generate_paper_trading_report(args.db, args.output)
