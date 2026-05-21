import argparse
import asyncio
import json
import logging
import time
import requests
import websockets
from typing import Dict, List, Optional, Tuple, Set
from src.config import config
from src.storage import StorageManager

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("logs/monitor.log", encoding="utf-8")
    ]
)
logger = logging.getLogger(__name__)

# 全局统计指标与状态
stats = {
    "start_time": 0.0,
    "markets_monitored": set(),
    "snapshots_saved": 0,
    "opportunities_detected": 0,
    "errors": 0
}

# 全局缓存结构：token_id -> { bids: [...], asks: [...], timestamp: time.time(), exchange_timestamp: str }
order_book_cache: Dict[str, dict] = {}


class SystemMonitor:
    """
    系统与性能监控类
    """
    def __init__(self):
        self.last_heartbeat = time.time()
        self.reconnect_count = 0
        self.latencies = []

    def record_heartbeat(self):
        self.last_heartbeat = time.time()
        logger.debug("系统心跳记录正常")

    def record_latency(self, ms: float):
        self.latencies.append(ms)
        if len(self.latencies) > 100:
            self.latencies.pop(0)

    def record_reconnect(self):
        self.reconnect_count += 1
        stats["errors"] += 1
        logger.warning(f"检测到 WebSocket 重连，当前重连次数: {self.reconnect_count}")


def discover_active_5m_markets(assets: List[str]) -> List[Dict]:
    """
    发现指定资产（例如 BTC, ETH）的活跃 5m 涨跌期权市场。
    """
    markets_dict = {}
    current_time = int(time.time())
    assets_lower = [a.lower() for a in assets]
    
    # 1. 确定性 Slug 生成
    current_window = current_time - (current_time % 300)
    windows = [current_window - 300, current_window, current_window + 300, current_window + 600, current_window + 900]
    
    for w in windows:
        for asset in assets_lower:
            slug = f"{asset}-updown-5m-{w}"
            url = f"https://gamma-api.polymarket.com/markets/slug/{slug}"
            try:
                res = requests.get(url, timeout=5)
                if res.status_code == 200:
                    m = res.json()
                    if m.get("active") and not m.get("closed"):
                        markets_dict[m["id"]] = m
            except Exception as e:
                logger.debug(f"通过 Slug 查询 {slug} 失败: {e}")

    # 2. 列表过滤机制
    list_url = "https://gamma-api.polymarket.com/markets?active=true&limit=100"
    try:
        res = requests.get(list_url, timeout=5)
        if res.status_code == 200:
            markets = res.json()
            for m in markets:
                slug = m.get("slug", "")
                m_asset = None
                if "btc-updown-5m" in slug:
                    m_asset = "btc"
                elif "eth-updown-5m" in slug:
                    m_asset = "eth"
                
                if m_asset and m_asset in assets_lower:
                    if m.get("active") and not m.get("closed"):
                        markets_dict[m["id"]] = m
    except Exception as e:
        logger.warning(f"拉取活跃市场列表失败: {e}")
        stats["errors"] += 1

    return list(markets_dict.values())


def parse_clob_token_ids(market: Dict) -> Tuple[Optional[str], Optional[str]]:
    """
    解析 Gamma API 中的 YES/NO token IDs
    """
    try:
        clob_ids_raw = market.get("clobTokenIds")
        outcomes_raw = market.get("outcomes")

        if not clob_ids_raw or not outcomes_raw:
            return None, None

        clob_ids = json.loads(clob_ids_raw) if isinstance(clob_ids_raw, str) else clob_ids_raw
        outcomes = json.loads(outcomes_raw) if isinstance(outcomes_raw, str) else outcomes_raw

        yes_token_id = None
        no_token_id = None

        for idx, outcome in enumerate(outcomes):
            outcome_lower = outcome.lower()
            if outcome_lower in ["yes", "up"]:
                yes_token_id = clob_ids[idx]
            elif outcome_lower in ["no", "down"]:
                no_token_id = clob_ids[idx]

        return yes_token_id, no_token_id
    except Exception as e:
        logger.error(f"解析 token_id 发生错误: {e}")
        stats["errors"] += 1
        return None, None


async def fetch_order_book_rest(token_id: str) -> Optional[Dict]:
    """
    通过 REST API 异步抓取最新订单簿作为 Fallback
    """
    url = f"{config.api_url}/book?token_id={token_id}"
    loop = asyncio.get_running_loop()
    try:
        start_time = time.time()
        # 将同步的 requests.get 放到 executor 线程池运行，防止阻塞主 loop
        res = await loop.run_in_executor(None, lambda: requests.get(url, timeout=5))
        latency = (time.time() - start_time) * 1000.0
        
        if res.status_code == 200:
            book = res.json()
            book["_latency_ms"] = latency
            return book
        elif res.status_code == 429:
            logger.warning("请求订单簿触发频控 (429)")
            stats["errors"] += 1
    except Exception as e:
        logger.error(f"REST 获取 Token {token_id} 订单簿失败: {e}")
        stats["errors"] += 1
    return None


def get_best_ask(book: Dict) -> Tuple[Optional[float], float]:
    """
    计算最优卖价及深度
    """
    asks = book.get("asks", [])
    if not asks:
        return None, 0.0

    parsed_asks = []
    for item in asks:
        try:
            parsed_asks.append((float(item["price"]), float(item["size"])))
        except (ValueError, KeyError):
            continue

    if not parsed_asks:
        return None, 0.0

    parsed_asks.sort(key=lambda x: x[0])
    return parsed_asks[0][0], parsed_asks[0][1]


def get_best_bid(book: Dict) -> Tuple[Optional[float], float]:
    """
    计算最优买价及深度
    """
    bids = book.get("bids", [])
    if not bids:
        return None, 0.0

    parsed_bids = []
    for item in bids:
        try:
            parsed_bids.append((float(item["price"]), float(item["size"])))
        except (ValueError, KeyError):
            continue

    if not parsed_bids:
        return None, 0.0

    parsed_bids.sort(key=lambda x: x[0], reverse=True)
    return parsed_bids[0][0], parsed_bids[0][1]


def check_stale_data(book_timestamp_str: str, max_lag_seconds: float = 5.0) -> Tuple[bool, float]:
    """
    检查订单簿数据是否陈旧（用于单元测试与兼容性）
    """
    try:
        book_time_ms = float(book_timestamp_str)
        book_time_sec = book_time_ms / 1000.0
        current_time_sec = time.time()
        lag = current_time_sec - book_time_sec
        is_stale = abs(lag) > max_lag_seconds
        return is_stale, lag
    except Exception:
        return True, 999.9


def check_arbitrage_opportunity(
    yes_ask: float,
    no_ask: float
) -> Tuple[float, float, bool]:
    """
    计算并判定套利机会存在（用于单元测试与兼容性）
    """
    gross_sum = yes_ask + no_ask
    gross_edge = 1.0 - gross_sum
    has_opportunity = gross_sum < 1.0
    return gross_sum, gross_edge, has_opportunity


def handle_ws_message(message_str: str):
    """
    解析并应用 WebSocket 行情更新
    """
    try:
        data = json.loads(message_str)
        event_type = data.get("event_type")
        
        if event_type == "book":
            asset_id = data.get("asset_id")
            if asset_id:
                order_book_cache[asset_id] = {
                    "bids": data.get("bids", []),
                    "asks": data.get("asks", []),
                    "timestamp": time.time(),
                    "exchange_timestamp": data.get("timestamp", str(int(time.time() * 1000)))
                }
        elif event_type == "price_change":
            price_changes = data.get("price_changes", [])
            for pc in price_changes:
                asset_id = pc.get("asset_id")
                if not asset_id:
                    continue
                
                # 若缓存不存在，则初始化为空
                if asset_id not in order_book_cache:
                    order_book_cache[asset_id] = {
                        "bids": [],
                        "asks": [],
                        "timestamp": time.time(),
                        "exchange_timestamp": data.get("timestamp", str(int(time.time() * 1000)))
                    }
                
                book = order_book_cache[asset_id]
                side = pc.get("side", "").upper()
                price = pc.get("price")
                size = float(pc.get("size", "0"))
                
                target = book["bids"] if side in ["BUY", "BID"] else book["asks"]
                
                # 应用增量价格/数量
                found = False
                for idx, level in enumerate(target):
                    if level["price"] == price:
                        if size <= 0.0:
                            target.pop(idx)
                        else:
                            level["size"] = str(size)
                        found = True
                        break
                if not found and size > 0.0:
                    target.append({"price": price, "size": str(size)})
                
                book["timestamp"] = time.time()
                book["exchange_timestamp"] = data.get("timestamp", str(int(time.time() * 1000)))
    except Exception as e:
        logger.debug(f"解析 WS 消息失败: {e}")
        stats["errors"] += 1


async def ws_listener_loop(
    ws_url: str, 
    token_ids_ref: Set[str], 
    reconnect_event: asyncio.Event, 
    stop_event: asyncio.Event, 
    sys_monitor: SystemMonitor,
    risk_manager: Optional[Any] = None
):
    """
    负责维护 WebSocket 连接、发起订阅与处理断线重连
    """
    # 转换 ws 地址格式
    if "clob.polymarket.com/ws" in ws_url:
        ws_url = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
        
    while not stop_event.is_set():
        try:
            logger.info(f"正在建立 WebSocket 连接: {ws_url}")
            async with websockets.connect(ws_url, ping_interval=10, ping_timeout=10) as ws:
                logger.info("WebSocket 连接建立成功，发送资产订阅...")
                if risk_manager:
                    risk_manager.set_websocket_status(True)
                
                # 订阅当前所有活跃 token IDs
                current_tokens = list(token_ids_ref)
                if current_tokens:
                    sub_msg = {
                        "type": "market",
                        "assets_ids": current_tokens,
                        "custom_feature_enabled": True
                    }
                    await ws.send(json.dumps(sub_msg))
                    logger.info(f"已订阅 {len(current_tokens)} 个 Token 行情")
                
                reconnect_event.clear()
                
                # 接收循环
                while not stop_event.is_set() and not reconnect_event.is_set():
                    try:
                        # 设定接收超时防假死
                        message = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        handle_ws_message(message)
                    except asyncio.TimeoutError:
                        continue
                    
                if reconnect_event.is_set():
                    logger.info("检测到活跃市场清单变更，主动重连以更新 WebSocket 订阅清单")
                    
        except Exception as e:
            if risk_manager:
                risk_manager.set_websocket_status(False)
            if not stop_event.is_set():
                logger.error(f"WebSocket 异常连接中断: {e}")
                sys_monitor.record_reconnect()
                await asyncio.sleep(2)  # 重试冷却


async def run_monitor_async(duration_minutes: float, assets: List[str]):
    """
    异步套利核心循环
    """
    stats["start_time"] = time.time()
    end_time = stats["start_time"] + (duration_minutes * 60)
    
    sys_monitor = SystemMonitor()
    storage = StorageManager("data/polymarket.db")
    
    # 初始化生产级风控、告警与对账组件
    from src.alerts import AlertManager
    from src.risk_manager import RiskManager
    from src.reconciler import Reconciler
    
    alert_manager = AlertManager(config)
    risk_manager = RiskManager(
        max_position_size_usd=config.max_position_size_usd,
        max_slippage=config.max_slippage,
        max_daily_loss_limit=config.max_daily_loss_limit,
        max_order_size_limit=config.max_order_size_limit,
        max_order_size_per_market=config.max_order_size_per_market,
        max_total_open_exposure=config.max_total_open_exposure,
        max_failed_leg_count_per_hour=config.max_failed_leg_count_per_hour,
        min_wallet_balance_threshold=config.min_wallet_balance_threshold,
        stale_data_threshold_seconds=config.stale_orderbook_threshold_seconds,
        min_seconds_to_expiry=config.avoid_last_seconds,
        dry_run=config.dry_run,
        storage=storage,
        alert_manager=alert_manager
    )
    reconciler = Reconciler(storage, alert_manager)
    last_reconciliation_time = time.time()
    
    # 状态控制信号
    stop_event = asyncio.Event()
    reconnect_event = asyncio.Event()
    
    # 动态 Token 管理引用
    token_ids_ref: Set[str] = set()
    monitored_markets_meta: List[Dict] = []
    
    # 启动 WebSocket 后台协程
    ws_task = asyncio.create_task(
        ws_listener_loop(config.ws_url, token_ids_ref, reconnect_event, stop_event, sys_monitor, risk_manager)
    )
    
    # 快照记录的时间戳控制：market_id -> last_save_time
    last_saved_snapshots: Dict[str, float] = {}
    
    logger.info("只读套利监控程序已就绪...")
    
    try:
        while time.time() < end_time:
            # 0. 生产级紧急熔断检测 & 定期对账
            if risk_manager.is_kill_switch_active():
                logger.critical("🚨 生产级熔断激活: 检测到 STOP_TRADING 文件存在，即刻退出程序！")
                import sys
                sys.exit(1)

            if time.time() - last_reconciliation_time >= 60.0:
                logger.info("🕒 执行每分钟定时对账核算...")
                reconciler.reconcile_open_orders([])
                reconciler.reconcile_positions({})
                last_reconciliation_time = time.time()

            sys_monitor.record_heartbeat()
            
            # 1. 定期扫描最新市场元数据并合并
            loop = asyncio.get_running_loop()
            discovered_raw = await loop.run_in_executor(None, lambda: discover_active_5m_markets(assets))
            
            new_tokens_detected = False
            for m in discovered_raw:
                market_id = m.get("id")
                slug = m.get("slug")
                yes_token, no_token = parse_clob_token_ids(m)
                
                if yes_token and no_token:
                    stats["markets_monitored"].add(slug)
                    
                    # 检查是否有新市场加入订阅
                    if yes_token not in token_ids_ref or no_token not in token_ids_ref:
                        token_ids_ref.add(yes_token)
                        token_ids_ref.add(no_token)
                        new_tokens_detected = True
                        
                    # 添加或更新监控列表
                    if not any(x.get("id") == market_id for x in monitored_markets_meta):
                        monitored_markets_meta.append(m)
                        
                        # 保存市场基本元数据到 SQLite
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
                            
                        market_payload = {
                            "market_id": market_id,
                            "slug": slug,
                            "asset": asset,
                            "condition_id": m.get("conditionId"),
                            "yes_token_id": yes_token,
                            "no_token_id": no_token,
                            "start_time": start_time_val,
                            "end_time": end_time_val,
                            "status": "active" if m.get("active") else "closed",
                            "created_at": int(time.time())
                        }
                        storage.save_market(market_payload)
            
            # 若有新资产发布，通知 WS 重连订阅
            if new_tokens_detected:
                reconnect_event.set()
            
            # 2. 依次检查每个活跃市场行情与套利计算
            for m in list(monitored_markets_meta):
                market_id = m.get("id")
                slug = m.get("slug")
                yes_token, no_token = parse_clob_token_ids(m)
                
                if not yes_token or not no_token:
                    continue
                
                # 初始化或获取缓存中的行情 (若没有或陈旧，自动发起 REST fallback)
                yes_book = order_book_cache.get(yes_token)
                if not yes_book:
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
                if not no_book:
                    book_data = await fetch_order_book_rest(no_token)
                    if book_data:
                        order_book_cache[no_token] = {
                            "bids": book_data.get("bids", []),
                            "asks": book_data.get("asks", []),
                            "timestamp": time.time(),
                            "exchange_timestamp": book_data.get("timestamp", str(int(time.time() * 1000)))
                        }
                        no_book = order_book_cache[no_token]
                
                # 检查数据是否由于未收到更新而陈旧 (超过 2 秒未更新即为 stale)
                now = time.time()
                yes_age = now - yes_book["timestamp"] if yes_book else 999.0
                no_age = now - no_book["timestamp"] if no_book else 999.0
                
                # 如果超过 2 秒且能从 REST 重新拉取以尝试恢复
                if yes_age > 2.0:
                    book_data = await fetch_order_book_rest(yes_token)
                    if book_data:
                        order_book_cache[yes_token] = {
                            "bids": book_data.get("bids", []),
                            "asks": book_data.get("asks", []),
                            "timestamp": time.time(),
                            "exchange_timestamp": book_data.get("timestamp", str(int(time.time() * 1000)))
                        }
                        yes_book = order_book_cache[yes_token]
                        yes_age = time.time() - yes_book["timestamp"]
                
                if no_age > 2.0:
                    book_data = await fetch_order_book_rest(no_token)
                    if book_data:
                        order_book_cache[no_token] = {
                            "bids": book_data.get("bids", []),
                            "asks": book_data.get("asks", []),
                            "timestamp": time.time(),
                            "exchange_timestamp": book_data.get("timestamp", str(int(time.time() * 1000)))
                        }
                        no_book = order_book_cache[no_token]
                        no_age = time.time() - no_book["timestamp"]
                
                is_stale = (yes_age > 2.0) or (no_age > 2.0) or (not yes_book) or (not no_book)
                max_age = max(yes_age, no_age)
                
                if not yes_book or not no_book:
                    continue
                
                # 获取最优报价
                yes_ask, yes_ask_size = get_best_ask(yes_book)
                no_ask, no_ask_size = get_best_ask(no_book)
                yes_bid, yes_bid_size = get_best_bid(yes_book)
                no_bid, no_bid_size = get_best_bid(no_book)
                
                if yes_ask is None or no_ask is None:
                    continue
                
                gross_sum = yes_ask + no_ask
                gross_edge = 1.0 - gross_sum
                has_opp = gross_sum < 1.0
                
                # 3. 每隔 5 秒（或者当盘口有更新时）持久化快照到 SQLite
                last_save = last_saved_snapshots.get(market_id, 0.0)
                if (now - last_save) >= 5.0:
                    snapshot_payload = {
                        "market_id": market_id,
                        "timestamp": int(float(yes_book.get("exchange_timestamp", "0"))),
                        "yes_best_bid": yes_bid,
                        "yes_best_ask": yes_ask,
                        "yes_best_ask_size": yes_ask_size,
                        "no_best_bid": no_bid,
                        "no_best_ask": no_ask,
                        "no_best_ask_size": no_ask_size,
                        "gross_sum": gross_sum,
                        "gross_edge": gross_edge,
                        "raw_json": json.dumps({"yes": yes_book, "no": no_book})
                    }
                    storage.save_orderbook_snapshot(snapshot_payload)
                    last_saved_snapshots[market_id] = now
                    stats["snapshots_saved"] += 1
                
                # 记录运行日志
                status_str = "STALE" if is_stale else "ACTIVE"
                log_data = (
                    f"市场: {slug} | 状态: {status_str} (账期延迟: {max_age:.2f}s) | "
                    f"YES卖价: {yes_ask:.3f} (量: {yes_ask_size:.1f}) | "
                    f"NO卖价: {no_ask:.3f} (量: {no_ask_size:.1f}) | "
                    f"价格总和: {gross_sum:.3f} | 毛套利空间: {gross_edge:.3f}"
                )
                
                # 4. 套利逻辑触发与存储记录
                if has_opp and not is_stale:
                    logger.info(f"✨【发现套利机会】✨ {log_data}")
                    
                    # 计算秒到期时间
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
                    
                    opp_payload = {
                        "market_id": market_id,
                        "timestamp": int(time.time() * 1000),
                        "yes_ask": yes_ask,
                        "no_ask": no_ask,
                        "gross_sum": gross_sum,
                        "gross_edge": gross_edge,
                        "max_fill_size": min(yes_ask_size, no_ask_size),
                        "estimated_fee": 0.0,
                        "estimated_slippage": 0.0,
                        "net_edge": gross_edge,
                        "seconds_to_expiry": seconds_to_expiry,
                        "notes": f"Detected with YES {yes_ask} (size: {yes_ask_size}) and NO {no_ask} (size: {no_ask_size})"
                    }
                    storage.save_opportunity(opp_payload)
                    stats["opportunities_detected"] += 1
                    
                    # 输出结构化 opportunity 日志
                    print(json.dumps({
                        "event": "ARBITRAGE_OPPORTUNITY",
                        "market_id": market_id,
                        "market_slug": slug,
                        "yes_best_ask": yes_ask,
                        "yes_best_ask_size": yes_ask_size,
                        "no_best_ask": no_ask,
                        "no_best_ask_size": no_ask_size,
                        "gross_sum": gross_sum,
                        "gross_edge": gross_edge,
                        "timestamp": int(time.time() * 1000),
                        "stale": False
                    }, ensure_ascii=False))
                else:
                    logger.info(log_data)
            
            # 主循环频度 1.0 秒
            await asyncio.sleep(1.0)
            
    finally:
        stop_event.set()
        reconnect_event.set()
        
        # 退出时取消后台协程并等待其关闭
        ws_task.cancel()
        try:
            await ws_task
        except asyncio.CancelledError:
            pass


def print_shutdown_summary():
    """
    优雅退出时打印监控期间的各项数据指标与统计
    """
    runtime = time.time() - stats["start_time"] if stats["start_time"] > 0 else 0.0
    
    print("\n" + "=" * 25 + " 监控运行总结 " + "=" * 25)
    print(f"运行时间 (runtime): {runtime:.2f} 秒")
    print(f"监控的市场数 (markets monitored): {len(stats['markets_monitored'])}")
    if stats["markets_monitored"]:
        print(f"具体市场列表: {', '.join(sorted(list(stats['markets_monitored'])))}")
    print(f"已保存快照数 (snapshots saved): {stats['snapshots_saved']}")
    print(f"检测到的套利机会数 (opportunities detected): {stats['opportunities_detected']}")
    print(f"异常与错误数 (errors): {stats['errors']}")
    print("=" * 64 + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Polymarket 5m Arbitrage Improved Monitor")
    parser.add_argument(
        "--duration-minutes",
        type=float,
        default=60.0,
        help="监控运行的总分钟数 (默认 60.0 分钟)"
    )
    parser.add_argument(
        "--assets",
        nargs="+",
        default=["BTC", "ETH"],
        help="监控资产种类列表，支持 BTC、ETH (默认包含两者)"
    )
    args = parser.parse_args()
    
    # 强制 DRY_RUN 实盘安全性保护判定
    if not config.is_dry_run():
        logger.critical("检测到 config.is_dry_run() = False! 本程序强制工作在只读/DRY_RUN 模式以保安全。")
        
    try:
        asyncio.run(run_monitor_async(args.duration_minutes, args.assets))
    except KeyboardInterrupt:
        logger.info("检测到键盘中断 (Ctrl+C)，开始优雅退出...")
    finally:
        print_shutdown_summary()
