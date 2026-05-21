"""
Polymarket 5分钟 BTC/ETH 套利模拟交易 CLI 入口

与 monitor 共享市场发现与行情获取逻辑，
但额外启用 PaperTrader 引擎对满足条件的机会执行模拟交易。
支持可配置的执行延迟与行情重检。

用法:
    python -m src.paper_trade --duration-minutes 60
    python -m src.paper_trade --duration-minutes 60 --latency-ms 250 --assets BTC
"""

import argparse
import asyncio
import json
import logging
import time
from typing import Dict, List, Set

from src.config import config
from src.storage import StorageManager
from src.paper_trader import PaperTrader
from src.monitor import (
    SystemMonitor,
    discover_active_5m_markets,
    parse_clob_token_ids,
    fetch_order_book_rest,
    get_best_ask,
    get_best_bid,
    order_book_cache,
    ws_listener_loop,
)

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("logs/paper_trade.log", encoding="utf-8")
    ]
)
logger = logging.getLogger(__name__)

# 全局统计
stats = {
    "start_time": 0.0,
    "markets_scanned": set(),
    "snapshots_evaluated": 0,
    "errors": 0,
}

# 全局 trader 引用 (供 shutdown summary 使用)
_global_trader: PaperTrader = None


async def run_paper_trade(duration_minutes: float, assets: List[str], latency_ms: float):
    """
    模拟交易主循环。
    """
    global _global_trader

    stats["start_time"] = time.time()
    end_time = stats["start_time"] + (duration_minutes * 60)

    sys_monitor = SystemMonitor()
    storage = StorageManager(config.sqlite_path)
    trader = PaperTrader(
        initial_balance=1000.0,
        fee_buffer=config.fee_buffer,
        slippage_buffer=config.slippage_buffer,
        max_order_size=config.max_order_size_limit,
        min_seconds_to_expiry=config.min_seconds_to_expiry,
        min_fill_size=1.0,
        latency_ms=latency_ms,
        min_net_edge=config.min_net_edge,
        dry_run=True
    )
    _global_trader = trader

    stop_event = asyncio.Event()
    reconnect_event = asyncio.Event()
    token_ids_ref: Set[str] = set()
    monitored_markets: List[Dict] = []

    # 启动 WebSocket 后台协程
    ws_task = asyncio.create_task(
        ws_listener_loop(config.ws_url, token_ids_ref, reconnect_event, stop_event, sys_monitor)
    )

    logger.info(f"模拟交易引擎启动，计划运行 {duration_minutes} 分钟...")
    logger.info(f"资产: {assets} | latency: {latency_ms}ms | fee: {trader.fee_buffer} | slippage: {trader.slippage_buffer}")
    logger.info("安全警示: 本系统仅执行模拟交易，不下任何真实订单。")

    try:
        while time.time() < end_time:
            sys_monitor.record_heartbeat()

            # 1. 发现市场
            loop = asyncio.get_running_loop()
            discovered = await loop.run_in_executor(
                None, lambda: discover_active_5m_markets(assets)
            )

            new_tokens = False
            for m in discovered:
                market_id = m.get("id")
                slug = m.get("slug")
                yes_token, no_token = parse_clob_token_ids(m)

                if yes_token and no_token:
                    stats["markets_scanned"].add(slug)

                    if yes_token not in token_ids_ref or no_token not in token_ids_ref:
                        token_ids_ref.add(yes_token)
                        token_ids_ref.add(no_token)
                        new_tokens = True

                    if not any(x.get("id") == market_id for x in monitored_markets):
                        monitored_markets.append(m)

                        asset = "BTC" if "btc-updown-5m" in slug else "ETH"
                        start_time_val = None
                        try:
                            start_time_val = int(slug.split("-")[-1])
                        except (ValueError, IndexError):
                            pass
                        end_time_val = None
                        close_time_iso = m.get("endDate")
                        if close_time_iso:
                            try:
                                from dateutil import parser
                                end_time_val = int(parser.parse(close_time_iso).timestamp())
                            except Exception:
                                pass
                        if not end_time_val and start_time_val:
                            end_time_val = start_time_val + 300

                        storage.save_market({
                            "market_id": market_id,
                            "slug": slug,
                            "asset": asset,
                            "condition_id": m.get("conditionId"),
                            "yes_token_id": yes_token,
                            "no_token_id": no_token,
                            "start_time": start_time_val,
                            "end_time": end_time_val,
                            "status": "active",
                            "created_at": int(time.time())
                        })

            if new_tokens:
                reconnect_event.set()

            # 2. 评估每个市场
            for m in list(monitored_markets):
                market_id = m.get("id")
                slug = m.get("slug")
                yes_token, no_token = parse_clob_token_ids(m)
                if not yes_token or not no_token:
                    continue

                # 获取行情 (初始)
                yes_book = order_book_cache.get(yes_token)
                if not yes_book or (time.time() - yes_book.get("timestamp", 0) > 2.0):
                    book_data = await fetch_order_book_rest(yes_token)
                    if book_data:
                        order_book_cache[yes_token] = {
                            "bids": book_data.get("bids", []),
                            "asks": book_data.get("asks", []),
                            "timestamp": time.time(),
                            "exchange_timestamp": book_data.get("timestamp", str(int(time.time() * 1000)))
                        }
                        yes_book = order_book_cache[yes_token]

                no_book = order_book_cache.get(no_token)
                if not no_book or (time.time() - no_book.get("timestamp", 0) > 2.0):
                    book_data = await fetch_order_book_rest(no_token)
                    if book_data:
                        order_book_cache[no_token] = {
                            "bids": book_data.get("bids", []),
                            "asks": book_data.get("asks", []),
                            "timestamp": time.time(),
                            "exchange_timestamp": book_data.get("timestamp", str(int(time.time() * 1000)))
                        }
                        no_book = order_book_cache[no_token]

                if not yes_book or not no_book:
                    continue

                yes_ask, yes_ask_size = get_best_ask(yes_book)
                no_ask, no_ask_size = get_best_ask(no_book)

                if yes_ask is None or no_ask is None:
                    continue

                stats["snapshots_evaluated"] += 1

                # 计算到期时间
                seconds_to_expiry = 0.0
                start_time_val = None
                try:
                    start_time_val = int(slug.split("-")[-1])
                except (ValueError, IndexError):
                    pass
                end_time_val = None
                close_time_iso = m.get("endDate")
                if close_time_iso:
                    try:
                        from dateutil import parser
                        end_time_val = int(parser.parse(close_time_iso).timestamp())
                    except Exception:
                        pass
                if not end_time_val and start_time_val:
                    end_time_val = start_time_val + 300
                if end_time_val:
                    seconds_to_expiry = float(max(0, end_time_val - int(time.time())))

                # 3. 构建 recheck 回调 (延迟后从缓存重新读取最新行情)
                _yt = yes_token
                _nt = no_token

                def make_recheck_fn(yt, nt):
                    def recheck():
                        yb = order_book_cache.get(yt)
                        nb = order_book_cache.get(nt)
                        ya, yas = get_best_ask(yb) if yb else (None, 0.0)
                        na, nas = get_best_ask(nb) if nb else (None, 0.0)
                        return ya, yas, na, nas
                    return recheck

                # 4. 评估并模拟交易
                trade = trader.evaluate_and_trade(
                    market_id=market_id,
                    yes_ask=yes_ask,
                    no_ask=no_ask,
                    yes_ask_size=yes_ask_size,
                    no_ask_size=no_ask_size,
                    seconds_to_expiry=seconds_to_expiry,
                    recheck_fn=make_recheck_fn(_yt, _nt)
                )

                if trade:
                    storage.save_paper_trade(trade)

            await asyncio.sleep(1.0)

    finally:
        stop_event.set()
        reconnect_event.set()
        ws_task.cancel()
        try:
            await ws_task
        except asyncio.CancelledError:
            pass


def print_shutdown_summary():
    """
    优雅退出时打印模拟交易统计摘要。
    """
    runtime = time.time() - stats["start_time"] if stats["start_time"] > 0 else 0.0

    print("\n" + "=" * 25 + " 模拟交易运行总结 " + "=" * 25)
    print(f"运行时间 (runtime): {runtime:.2f} 秒")
    print(f"扫描的市场数 (markets scanned): {len(stats['markets_scanned'])}")
    print(f"评估的快照数 (snapshots evaluated): {stats['snapshots_evaluated']}")
    print(f"异常与错误数 (errors): {stats['errors']}")

    if _global_trader:
        metrics = _global_trader.get_metrics()
        print(f"\n--- 交易引擎指标 ---")
        print(f"执行延迟 (latency): {metrics['latency_ms']}ms")
        print(f"检测到的机会数 (opportunities detected): {metrics['opportunities_detected']}")
        print(f"错过的机会数 (opportunities missed): {metrics['opportunities_missed']}")
        print(f"完全成交 (full_fill): {metrics['full_fill_count']}")
        print(f"部分成交 (partial_fill): {metrics['partial_fill_count']}")
        print(f"单腿失败 (failed_leg): {metrics['failed_leg_count']}")
        print(f"延迟后跳过 (skipped_after_latency): {metrics['skipped_after_latency_count']}")
        print(f"Gross PnL: {metrics['gross_pnl']:.4f} USDC")
        print(f"Net PnL: {metrics['net_pnl']:.4f} USDC")
        print(f"平均 Edge: {metrics['average_edge']:.6f}")
        print(f"最大回撤 (max drawdown): {metrics['max_drawdown']:.4f} USDC")
        print(f"资金利用率 (capital utilization): {metrics['capital_utilization'] * 100:.1f}%")
        print(f"剩余余额: {metrics['remaining_balance']:.2f} USDC")

    print("=" * 68 + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Polymarket 5m Paper Trading Engine")
    parser.add_argument(
        "--duration-minutes",
        type=float,
        default=60.0,
        help="模拟交易运行的总分钟数 (默认 60.0 分钟)"
    )
    parser.add_argument(
        "--assets",
        nargs="+",
        default=["BTC", "ETH"],
        help="监控资产种类列表 (默认 BTC ETH)"
    )
    parser.add_argument(
        "--latency-ms",
        type=float,
        default=500.0,
        choices=[100.0, 250.0, 500.0, 1000.0],
        help="模拟执行延迟毫秒数 (默认 500ms，可选: 100, 250, 500, 1000)"
    )
    args = parser.parse_args()

    if not config.is_dry_run():
        logger.critical("检测到 config.is_dry_run() = False! 模拟交易引擎强制工作在 DRY_RUN 模式。")

    try:
        asyncio.run(run_paper_trade(args.duration_minutes, args.assets, args.latency_ms))
    except KeyboardInterrupt:
        logger.info("检测到键盘中断 (Ctrl+C)，开始优雅退出...")
    finally:
        print_shutdown_summary()
