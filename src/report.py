"""
Polymarket 5分钟 BTC/ETH 套利研究报告生成模块

从 SQLite 数据库中读取已收集的快照和套利机会数据，
计算统计分布指标，并输出结构化的 Markdown 研究报告。

用法：
    python -m src.report --db data/polymarket.db
"""

import argparse
import logging
import sqlite3
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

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
    c = f + 1
    if c >= n:
        return sorted_data[-1]
    d = k - f
    return sorted_data[f] + d * (sorted_data[c] - sorted_data[f])


def format_edge(value: float) -> str:
    """格式化 edge 值为 bps 和 百分比双重显示"""
    return f"{value:.4f} ({value * 100:.2f}%)"


def generate_report(db_path: str, output_path: str = "reports/opportunity_report.md"):
    """
    读取 SQLite 数据库并生成 Markdown 格式的套利研究报告。
    """
    db_file = Path(db_path)
    if not db_file.exists():
        logger.error(f"数据库文件不存在: {db_path}")
        print(f"错误: 数据库文件 {db_path} 不存在。请先运行 monitor 收集数据。")
        return

    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    # ── 1. 基本统计 ──────────────────────────────────────────────
    cursor.execute("SELECT COUNT(*) FROM orderbook_snapshots")
    total_snapshots = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM detected_opportunities")
    total_opportunities = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM markets")
    total_markets = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(DISTINCT asset) FROM markets")
    total_assets = cursor.fetchone()[0]

    # 时间范围 (基于快照时间戳, 毫秒级)
    cursor.execute("SELECT MIN(timestamp), MAX(timestamp) FROM orderbook_snapshots")
    ts_row = cursor.fetchone()
    min_ts = ts_row[0] or 0
    max_ts = ts_row[1] or 0

    # 快照的时间戳是毫秒级的交易所时间戳
    duration_hours = (max_ts - min_ts) / (1000.0 * 3600.0) if max_ts > min_ts else 0.0
    opps_per_hour = total_opportunities / duration_hours if duration_hours > 0 else 0.0

    # ── 2. 机会详细统计 ──────────────────────────────────────────
    cursor.execute("""
        SELECT gross_edge, gross_sum, max_fill_size, seconds_to_expiry,
               yes_ask, no_ask, estimated_fee, estimated_slippage, net_edge, notes
        FROM detected_opportunities
        ORDER BY timestamp
    """)
    opp_rows = cursor.fetchall()

    gross_edges = [r["gross_edge"] for r in opp_rows if r["gross_edge"] is not None]
    gross_sums = [r["gross_sum"] for r in opp_rows if r["gross_sum"] is not None]
    fill_sizes = [r["max_fill_size"] for r in opp_rows if r["max_fill_size"] is not None]
    expiry_secs = [r["seconds_to_expiry"] for r in opp_rows if r["seconds_to_expiry"] is not None]

    # ── 3. 按资产分类统计 ────────────────────────────────────────
    cursor.execute("""
        SELECT m.asset, COUNT(o.id) as cnt
        FROM detected_opportunities o
        LEFT JOIN markets m ON o.market_id = m.market_id
        GROUP BY m.asset
    """)
    asset_breakdown = {r["asset"] or "UNKNOWN": r["cnt"] for r in cursor.fetchall()}

    # 快照的资产分类
    cursor.execute("""
        SELECT m.asset, COUNT(s.id) as cnt
        FROM orderbook_snapshots s
        LEFT JOIN markets m ON s.market_id = m.market_id
        GROUP BY m.asset
    """)
    snapshot_by_asset = {r["asset"] or "UNKNOWN": r["cnt"] for r in cursor.fetchall()}

    # ── 4. 到期时间桶分类 ────────────────────────────────────────
    expiry_buckets = {
        "0-30s": 0,
        "30-60s": 0,
        "60-120s": 0,
        "120-180s": 0,
        "180-300s": 0,
        ">300s": 0
    }
    for s in expiry_secs:
        if s <= 30:
            expiry_buckets["0-30s"] += 1
        elif s <= 60:
            expiry_buckets["30-60s"] += 1
        elif s <= 120:
            expiry_buckets["60-120s"] += 1
        elif s <= 180:
            expiry_buckets["120-180s"] += 1
        elif s <= 300:
            expiry_buckets["180-300s"] += 1
        else:
            expiry_buckets[">300s"] += 1

    # ── 5. 假机会 (Fake Opportunity) 检测 ────────────────────────
    warnings = []
    for r in opp_rows:
        opp_warnings = []
        market_id = r["market_id"] if "market_id" in r.keys() else "?"

        # 挂单量过小 (< 10 USDC)
        if r["max_fill_size"] is not None and r["max_fill_size"] < 10.0:
            opp_warnings.append("挂单量过小 (max_fill_size < 10 USDC)")

        # 即将到期 (< 30 秒)
        if r["seconds_to_expiry"] is not None and r["seconds_to_expiry"] < 30.0:
            opp_warnings.append("即将到期 (< 30s)")

        # gross edge 过小 (低于合理成本估算)
        estimated_cost = 0.005  # 默认预估费用 + 滑点
        if r["gross_edge"] is not None and r["gross_edge"] < estimated_cost:
            opp_warnings.append(f"毛利低于预估成本 (gross_edge {r['gross_edge']:.4f} < {estimated_cost})")

        if opp_warnings:
            warnings.append({
                "market_id": market_id,
                "gross_edge": r["gross_edge"],
                "max_fill_size": r["max_fill_size"],
                "seconds_to_expiry": r["seconds_to_expiry"],
                "reasons": opp_warnings
            })

    # ── 6. 全量快照的 gross_edge 分布（含负值与无套利场景） ────────
    cursor.execute("SELECT gross_edge FROM orderbook_snapshots WHERE gross_edge IS NOT NULL")
    all_snapshot_edges = [r["gross_edge"] for r in cursor.fetchall()]

    conn.close()

    # ═══════════════════════════════════════════════════════════════
    # 开始生成 Markdown 报告
    # ═══════════════════════════════════════════════════════════════
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    lines = []
    lines.append("# Polymarket 5分钟 BTC/ETH 套利机会研究报告")
    lines.append("")
    lines.append(f"> 报告生成时间: {now_str}")
    lines.append(f"> 数据来源: `{db_path}`")
    lines.append("")
    lines.append("---")
    lines.append("")

    # ── 1. 总览 ─────────────────────────────────────────────────
    lines.append("## 1. 数据总览")
    lines.append("")
    lines.append("| 指标 | 值 |")
    lines.append("|------|-----|")
    lines.append(f"| 监控的市场总数 | {total_markets} |")
    lines.append(f"| 资产种类 | {total_assets} |")
    lines.append(f"| 订单簿快照总数 | {total_snapshots} |")
    lines.append(f"| 检测到的套利机会总数 | {total_opportunities} |")
    lines.append(f"| 数据采集时间跨度 | {duration_hours:.2f} 小时 |")
    lines.append(f"| 机会频率 (每小时) | {opps_per_hour:.2f} |")
    lines.append("")

    # 快照按资产分布
    if snapshot_by_asset:
        lines.append("### 快照按资产分布")
        lines.append("")
        lines.append("| 资产 | 快照数 |")
        lines.append("|------|--------|")
        for asset, cnt in sorted(snapshot_by_asset.items()):
            lines.append(f"| {asset} | {cnt} |")
        lines.append("")

    # ── 2. Gross Edge 分布 ──────────────────────────────────────
    lines.append("## 2. Gross Edge 分布")
    lines.append("")

    if gross_edges:
        lines.append("### 2.1 检测到的套利机会 Gross Edge")
        lines.append("")
        lines.append("| 统计量 | 值 |")
        lines.append("|--------|-----|")
        lines.append(f"| 最小值 (min) | {format_edge(min(gross_edges))} |")
        lines.append(f"| P25 | {format_edge(percentile(gross_edges, 25))} |")
        lines.append(f"| 中位数 (median) | {format_edge(percentile(gross_edges, 50))} |")
        lines.append(f"| P75 | {format_edge(percentile(gross_edges, 75))} |")
        lines.append(f"| P95 | {format_edge(percentile(gross_edges, 95))} |")
        lines.append(f"| 最大值 (max) | {format_edge(max(gross_edges))} |")
        lines.append(f"| 平均值 (mean) | {format_edge(statistics.mean(gross_edges))} |")
        if len(gross_edges) > 1:
            lines.append(f"| 标准差 (stdev) | {statistics.stdev(gross_edges):.6f} |")
        lines.append("")
    else:
        lines.append("> [!NOTE]")
        lines.append("> 暂无检测到的套利机会数据，无法计算 Gross Edge 分布。")
        lines.append("> 请延长 monitor 运行时间以收集更多数据。")
        lines.append("")

    if all_snapshot_edges:
        lines.append("### 2.2 全量快照 Gross Edge 分布（含无套利场景）")
        lines.append("")
        lines.append("| 统计量 | 值 |")
        lines.append("|--------|-----|")
        lines.append(f"| 最小值 (min) | {format_edge(min(all_snapshot_edges))} |")
        lines.append(f"| P25 | {format_edge(percentile(all_snapshot_edges, 25))} |")
        lines.append(f"| 中位数 (median) | {format_edge(percentile(all_snapshot_edges, 50))} |")
        lines.append(f"| P75 | {format_edge(percentile(all_snapshot_edges, 75))} |")
        lines.append(f"| P95 | {format_edge(percentile(all_snapshot_edges, 95))} |")
        lines.append(f"| 最大值 (max) | {format_edge(max(all_snapshot_edges))} |")
        lines.append(f"| 平均值 (mean) | {format_edge(statistics.mean(all_snapshot_edges))} |")
        if len(all_snapshot_edges) > 1:
            lines.append(f"| 标准差 (stdev) | {statistics.stdev(all_snapshot_edges):.6f} |")
        lines.append("")

        # 正向 edge (gross_edge > 0) 占比
        positive_edges = [e for e in all_snapshot_edges if e > 0]
        pct_positive = (len(positive_edges) / len(all_snapshot_edges)) * 100 if all_snapshot_edges else 0
        lines.append(f"- 正向 Edge (gross_edge > 0) 的快照占比: **{pct_positive:.1f}%** ({len(positive_edges)}/{len(all_snapshot_edges)})")
        lines.append("")

    # ── 3. Net Edge 敏感性分析 ──────────────────────────────────
    lines.append("## 3. Net Edge 敏感性分析")
    lines.append("")
    lines.append("在不同费用 (fee_buffer) 和滑点 (slippage_buffer) 假设下，对所有快照的 gross_edge 进行扣减，")
    lines.append("统计仍然为正的 net_edge 数量。")
    lines.append("")

    fee_buffers = [0.001, 0.002, 0.005, 0.01]
    slippage_buffers = [0.001, 0.002, 0.005]

    lines.append("| fee_buffer | slippage_buffer | 总成本 | 正Net Edge快照数 | 占比 | 正Net Edge均值 |")
    lines.append("|------------|-----------------|--------|------------------|------|----------------|")

    for fee in fee_buffers:
        for slip in slippage_buffers:
            total_cost = fee + slip
            net_edges = [e - total_cost for e in all_snapshot_edges]
            positive_net = [n for n in net_edges if n > 0]
            count_pos = len(positive_net)
            pct = (count_pos / len(all_snapshot_edges) * 100) if all_snapshot_edges else 0
            mean_pos = statistics.mean(positive_net) if positive_net else 0.0
            lines.append(
                f"| {fee:.3f} | {slip:.3f} | {total_cost:.3f} | "
                f"{count_pos} | {pct:.1f}% | {mean_pos:.4f} |"
            )
    lines.append("")

    # 如果有 detected_opportunities 数据则额外做一次
    if gross_edges:
        lines.append("### 仅针对已检测到的套利机会")
        lines.append("")
        lines.append("| fee_buffer | slippage_buffer | 总成本 | 仍为正值数量 | 占比 | Net Edge 均值 |")
        lines.append("|------------|-----------------|--------|-------------|------|---------------|")
        for fee in fee_buffers:
            for slip in slippage_buffers:
                total_cost = fee + slip
                net_edges = [e - total_cost for e in gross_edges]
                positive_net = [n for n in net_edges if n > 0]
                count_pos = len(positive_net)
                pct = (count_pos / len(gross_edges) * 100) if gross_edges else 0
                mean_pos = statistics.mean(positive_net) if positive_net else 0.0
                lines.append(
                    f"| {fee:.3f} | {slip:.3f} | {total_cost:.3f} | "
                    f"{count_pos} | {pct:.1f}% | {mean_pos:.4f} |"
                )
        lines.append("")

    # ── 4. Max Fill Size 分布 ──────────────────────────────────
    lines.append("## 4. Max Fill Size 分布")
    lines.append("")

    if fill_sizes:
        lines.append("| 统计量 | 值 (USDC) |")
        lines.append("|--------|-----------|")
        lines.append(f"| 最小值 | {min(fill_sizes):.2f} |")
        lines.append(f"| P25 | {percentile(fill_sizes, 25):.2f} |")
        lines.append(f"| 中位数 | {percentile(fill_sizes, 50):.2f} |")
        lines.append(f"| P75 | {percentile(fill_sizes, 75):.2f} |")
        lines.append(f"| P95 | {percentile(fill_sizes, 95):.2f} |")
        lines.append(f"| 最大值 | {max(fill_sizes):.2f} |")
        lines.append(f"| 平均值 | {statistics.mean(fill_sizes):.2f} |")
        lines.append("")

        # 按大小分桶
        size_buckets = {"<10": 0, "10-50": 0, "50-100": 0, "100-500": 0, "500-1000": 0, ">1000": 0}
        for s in fill_sizes:
            if s < 10:
                size_buckets["<10"] += 1
            elif s < 50:
                size_buckets["10-50"] += 1
            elif s < 100:
                size_buckets["50-100"] += 1
            elif s < 500:
                size_buckets["100-500"] += 1
            elif s < 1000:
                size_buckets["500-1000"] += 1
            else:
                size_buckets[">1000"] += 1

        lines.append("### Fill Size 分桶")
        lines.append("")
        lines.append("| 桶 (USDC) | 数量 | 占比 |")
        lines.append("|-----------|------|------|")
        for bucket, cnt in size_buckets.items():
            pct = (cnt / len(fill_sizes) * 100) if fill_sizes else 0
            lines.append(f"| {bucket} | {cnt} | {pct:.1f}% |")
        lines.append("")
    else:
        lines.append("> [!NOTE]")
        lines.append("> 暂无检测到的套利机会，无法分析 Fill Size 分布。")
        lines.append("")

    # ── 5. 按资产分类 ──────────────────────────────────────────
    lines.append("## 5. 套利机会按资产分类")
    lines.append("")

    if asset_breakdown:
        lines.append("| 资产 | 机会数 | 占比 |")
        lines.append("|------|--------|------|")
        for asset, cnt in sorted(asset_breakdown.items()):
            pct = (cnt / total_opportunities * 100) if total_opportunities > 0 else 0
            lines.append(f"| {asset} | {cnt} | {pct:.1f}% |")
        lines.append("")
    else:
        lines.append("> [!NOTE]")
        lines.append("> 暂无检测到的套利机会数据。")
        lines.append("")

    # ── 6. 按到期时间分桶 ──────────────────────────────────────
    lines.append("## 6. 套利机会按到期时间分桶")
    lines.append("")

    if any(v > 0 for v in expiry_buckets.values()):
        lines.append("| 到期时间桶 | 数量 | 占比 |")
        lines.append("|-----------|------|------|")
        for bucket, cnt in expiry_buckets.items():
            pct = (cnt / total_opportunities * 100) if total_opportunities > 0 else 0
            lines.append(f"| {bucket} | {cnt} | {pct:.1f}% |")
        lines.append("")
    else:
        lines.append("> [!NOTE]")
        lines.append("> 暂无检测到的套利机会数据。")
        lines.append("")

    # ── 7. 假机会预警 ──────────────────────────────────────────
    lines.append("## 7. ⚠️ 假机会预警 (Fake Opportunity Warnings)")
    lines.append("")
    lines.append("以下条件可能标志着「看起来有利但实际上无法执行」的假机会：")
    lines.append("")
    lines.append("- **挂单量过小** (`max_fill_size < 10 USDC`)：无法支撑有意义的成交")
    lines.append("- **即将到期** (`seconds_to_expiry < 30s`)：订单可能无法在到期前成功提交和确认")
    lines.append("- **毛利低于成本** (`gross_edge < 0.005`)：在扣除费用和滑点后大概率无利可图")
    lines.append("- **数据陈旧** (`stale orderbook`)：行情延迟导致的幽灵机会")
    lines.append("")

    if warnings:
        lines.append(f"共检测到 **{len(warnings)}** 个可疑机会（占总机会的 "
                      f"{len(warnings) / total_opportunities * 100:.1f}%）：" if total_opportunities > 0 else
                      f"共检测到 **{len(warnings)}** 个可疑机会：")
        lines.append("")
        lines.append("| # | Market ID | Gross Edge | Fill Size | 到期秒数 | 原因 |")
        lines.append("|---|-----------|------------|-----------|---------|------|")
        for idx, w in enumerate(warnings[:50], 1):  # 最多显示 50 条
            reasons = "; ".join(w["reasons"])
            ge = f"{w['gross_edge']:.4f}" if w["gross_edge"] is not None else "N/A"
            fs = f"{w['max_fill_size']:.1f}" if w["max_fill_size"] is not None else "N/A"
            tte = f"{w['seconds_to_expiry']:.0f}" if w["seconds_to_expiry"] is not None else "N/A"
            lines.append(f"| {idx} | {w['market_id'][:16]}... | {ge} | {fs} | {tte} | {reasons} |")
        lines.append("")
    else:
        if total_opportunities > 0:
            lines.append("> [!TIP]")
            lines.append("> 所有检测到的套利机会均未触发假机会预警。")
        else:
            lines.append("> [!NOTE]")
            lines.append("> 尚未检测到任何套利机会，假机会预警无数据。")
        lines.append("")

    # ── 8. 研究结论与下一步建议 ─────────────────────────────────
    lines.append("## 8. 研究结论与下一步建议")
    lines.append("")

    if total_opportunities == 0:
        lines.append("> [!IMPORTANT]")
        lines.append("> 在当前采集周期内 **未检测到任何 gross_sum < 1.0 的套利机会**。")
        lines.append("> 这表明 Polymarket 5分钟 BTC/ETH 涨跌期权的做市效率较高，")
        lines.append("> YES + NO 卖价之和在绝大多数情况下大于等于 1.0。")
        lines.append("")
        lines.append("### 建议")
        lines.append("")
        lines.append("1. **延长采集时间**：当前数据量较小，建议持续运行 monitor 至少 1-4 小时以覆盖不同的市场活跃度周期。")
        lines.append("2. **扩大监控范围**：尝试同时监控 BTC 和 ETH，并考虑覆盖更远期的 5 分钟窗口。")
        lines.append("3. **降低检测阈值**：考虑记录 gross_edge ≥ -0.005 的「近似机会」以分析分布尾部特征。")
        lines.append("4. **高频采集**：将快照频率提升至 1 秒/次，以捕获更短暂的价格异常。")
    else:
        profitable_at_5bps = len([e for e in gross_edges if e > 0.005])
        pct_profitable = (profitable_at_5bps / total_opportunities * 100) if total_opportunities > 0 else 0
        lines.append(f"- 在 {duration_hours:.2f} 小时的采集窗口内，共检测到 **{total_opportunities}** 个套利机会。")
        lines.append(f"- 扣除 0.5% 综合成本后仍然为正的机会占比: **{pct_profitable:.1f}%**")
        if warnings:
            lines.append(f"- 其中 **{len(warnings)}** 个被标记为可疑假机会。")
        lines.append("")
        lines.append("### 建议")
        lines.append("")
        lines.append("1. 关注 P95 的 gross_edge 和 fill_size，评估头部机会的实际可执行性。")
        lines.append("2. 重点分析到期时间 > 60s 且 fill_size > 50 USDC 的高质量机会。")
        lines.append("3. 通过 paper_trader 模拟实际执行延迟对利润的侵蚀程度。")
    lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(f"*本报告由 `src/report.py` 自动生成，数据截止时间: {now_str}*")
    lines.append("")

    # ── 写入文件 ─────────────────────────────────────────────────
    output_file = Path(output_path)
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print(f"✅ 报告已生成: {output_file.resolve()}")
    print(f"   快照总数: {total_snapshots}")
    print(f"   套利机会数: {total_opportunities}")
    print(f"   假机会预警数: {len(warnings)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Polymarket 5m 套利研究报告生成器")
    parser.add_argument(
        "--db",
        type=str,
        default="data/polymarket.db",
        help="SQLite 数据库文件路径 (默认: data/polymarket.db)"
    )
    parser.add_argument(
        "--output",
        type=str,
        default="reports/opportunity_report.md",
        help="报告输出路径 (默认: reports/opportunity_report.md)"
    )
    args = parser.parse_args()
    generate_report(args.db, args.output)
