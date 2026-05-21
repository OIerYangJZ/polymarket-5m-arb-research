import json
import sqlite3
import time
from pathlib import Path
from typing import Dict, Any, Optional

class StorageManager:
    """
    数据持久化模块
    基于 SQLite 管理 markets, orderbook_snapshots 和 detected_opportunities 数据表。
    """
    def __init__(self, db_path: str = "data/polymarket.db"):
        self.db_path = Path(db_path)
        # 确保父目录存在
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        """
        获取数据库连接。
        """
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        """
        初始化 SQLite 数据表结构。
        """
        with self._get_connection() as conn:
            cursor = conn.cursor()
            
            # 1. markets 表
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS markets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    market_id TEXT UNIQUE,
                    slug TEXT,
                    asset TEXT,
                    condition_id TEXT,
                    yes_token_id TEXT,
                    no_token_id TEXT,
                    start_time INTEGER,
                    end_time INTEGER,
                    status TEXT,
                    created_at INTEGER
                )
            """)
            
            # 2. orderbook_snapshots 表
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS orderbook_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    market_id TEXT,
                    timestamp INTEGER,
                    yes_best_bid REAL,
                    yes_best_ask REAL,
                    yes_best_ask_size REAL,
                    no_best_bid REAL,
                    no_best_ask REAL,
                    no_best_ask_size REAL,
                    gross_sum REAL,
                    gross_edge REAL,
                    raw_json TEXT
                )
            """)
            
            # 3. detected_opportunities 表
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS detected_opportunities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    market_id TEXT,
                    timestamp INTEGER,
                    yes_ask REAL,
                    no_ask REAL,
                    gross_sum REAL,
                    gross_edge REAL,
                    max_fill_size REAL,
                    estimated_fee REAL,
                    estimated_slippage REAL,
                    net_edge REAL,
                    seconds_to_expiry REAL,
                    notes TEXT
                )
            """)
            
            # 4. paper_trades 表
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS paper_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp INTEGER,
                    market_id TEXT,
                    yes_price REAL,
                    no_price REAL,
                    size REAL,
                    gross_edge REAL,
                    net_edge REAL,
                    estimated_fee REAL,
                    estimated_slippage REAL,
                    expected_profit REAL,
                    seconds_to_expiry REAL,
                    fill_status TEXT,
                    latency_ms REAL
                )
            """)
            
            # 5. live_trades 表
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS live_trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp INTEGER,
                    market_id TEXT,
                    yes_price REAL,
                    no_price REAL,
                    size REAL,
                    gross_edge REAL,
                    net_edge REAL,
                    estimated_fee REAL,
                    estimated_slippage REAL,
                    realized_pnl REAL,
                    seconds_to_expiry REAL,
                    status TEXT,
                    order_ids TEXT
                )
            """)

            # 迁移逻辑：如果已经有表但是没有 latency_ms 列，则添加
            cursor.execute("PRAGMA table_info(paper_trades)")
            columns = [row[1] for row in cursor.fetchall()]
            if columns and "latency_ms" not in columns:
                cursor.execute("ALTER TABLE paper_trades ADD COLUMN latency_ms REAL")
                
            conn.commit()

    def save_market(self, market_data: Dict[str, Any]) -> bool:
        """
        保存或更新预测市场元数据。
        """
        query = """
            INSERT OR REPLACE INTO markets (
                market_id, slug, asset, condition_id, yes_token_id, no_token_id, 
                start_time, end_time, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        try:
            with self._get_connection() as conn:
                conn.execute(query, (
                    market_data.get("market_id"),
                    market_data.get("slug"),
                    market_data.get("asset"),
                    market_data.get("condition_id"),
                    market_data.get("yes_token_id"),
                    market_data.get("no_token_id"),
                    market_data.get("start_time"),
                    market_data.get("end_time"),
                    market_data.get("status"),
                    market_data.get("created_at", int(time.time()))
                ))
                conn.commit()
            return True
        except Exception as e:
            # 实际场景下需记录日志
            print(f"Error saving market to DB: {e}")
            return False

    def save_orderbook_snapshot(self, snapshot_data: Dict[str, Any]) -> bool:
        """
        保存订单簿盘口快照。
        """
        query = """
            INSERT INTO orderbook_snapshots (
                market_id, timestamp, yes_best_bid, yes_best_ask, yes_best_ask_size,
                no_best_bid, no_best_ask, no_best_ask_size, gross_sum, gross_edge, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        try:
            with self._get_connection() as conn:
                conn.execute(query, (
                    snapshot_data.get("market_id"),
                    snapshot_data.get("timestamp"),
                    snapshot_data.get("yes_best_bid"),
                    snapshot_data.get("yes_best_ask"),
                    snapshot_data.get("yes_best_ask_size"),
                    snapshot_data.get("no_best_bid"),
                    snapshot_data.get("no_best_ask"),
                    snapshot_data.get("no_best_ask_size"),
                    snapshot_data.get("gross_sum"),
                    snapshot_data.get("gross_edge"),
                    snapshot_data.get("raw_json")
                ))
                conn.commit()
            return True
        except Exception as e:
            print(f"Error saving orderbook snapshot to DB: {e}")
            return False

    def save_opportunity(self, opp_data: Dict[str, Any]) -> bool:
        """
        保存检测到的套利机会。
        """
        query = """
            INSERT INTO detected_opportunities (
                market_id, timestamp, yes_ask, no_ask, gross_sum, gross_edge,
                max_fill_size, estimated_fee, estimated_slippage, net_edge, seconds_to_expiry, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        try:
            with self._get_connection() as conn:
                conn.execute(query, (
                    opp_data.get("market_id"),
                    opp_data.get("timestamp"),
                    opp_data.get("yes_ask"),
                    opp_data.get("no_ask"),
                    opp_data.get("gross_sum"),
                    opp_data.get("gross_edge"),
                    opp_data.get("max_fill_size"),
                    opp_data.get("estimated_fee"),
                    opp_data.get("estimated_slippage"),
                    opp_data.get("net_edge"),
                    opp_data.get("seconds_to_expiry"),
                    opp_data.get("notes")
                ))
                conn.commit()
            return True
        except Exception as e:
            print(f"Error saving opportunity to DB: {e}")
            return False

    def save_paper_trade(self, trade_data: Dict[str, Any]) -> bool:
        """
        保存模拟交易记录。
        """
        query = """
            INSERT INTO paper_trades (
                timestamp, market_id, yes_price, no_price, size,
                gross_edge, net_edge, estimated_fee, estimated_slippage,
                expected_profit, seconds_to_expiry, fill_status, latency_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        try:
            with self._get_connection() as conn:
                conn.execute(query, (
                    trade_data.get("timestamp"),
                    trade_data.get("market_id"),
                    trade_data.get("yes_price"),
                    trade_data.get("no_price"),
                    trade_data.get("size"),
                    trade_data.get("gross_edge"),
                    trade_data.get("net_edge"),
                    trade_data.get("estimated_fee"),
                    trade_data.get("estimated_slippage"),
                    trade_data.get("expected_profit"),
                    trade_data.get("seconds_to_expiry"),
                    trade_data.get("fill_status"),
                    trade_data.get("latency_ms", 500.0)
                ))
                conn.commit()
            return True
        except Exception as e:
            print(f"Error saving paper trade to DB: {e}")
            return False

    def save_live_trade(self, trade_data: Dict[str, Any]) -> bool:
        """
        保存实盘交易记录。
        """
        query = """
            INSERT INTO live_trades (
                timestamp, market_id, yes_price, no_price, size,
                gross_edge, net_edge, estimated_fee, estimated_slippage,
                realized_pnl, seconds_to_expiry, status, order_ids
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        try:
            with self._get_connection() as conn:
                conn.execute(query, (
                    trade_data.get("timestamp"),
                    trade_data.get("market_id"),
                    trade_data.get("yes_price"),
                    trade_data.get("no_price"),
                    trade_data.get("size"),
                    trade_data.get("gross_edge"),
                    trade_data.get("net_edge"),
                    trade_data.get("estimated_fee"),
                    trade_data.get("estimated_slippage"),
                    trade_data.get("realized_pnl"),
                    trade_data.get("seconds_to_expiry"),
                    trade_data.get("status"),
                    trade_data.get("order_ids")
                ))
                conn.commit()
            return True
        except Exception as e:
            print(f"Error saving live trade to DB: {e}")
            return False

    def get_daily_realized_loss(self, since_timestamp_ms: int) -> float:
        """
        获取自指定时间戳（毫秒）以来的累计实现亏损（realized loss）。
        亏损定义为 realized_pnl < 0 的部分的绝对值之和。
        """
        query = """
            SELECT SUM(realized_pnl) FROM live_trades 
            WHERE timestamp >= ? AND realized_pnl < 0
        """
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(query, (since_timestamp_ms,))
                val = cursor.fetchone()[0]
                return abs(val) if val is not None else 0.0
        except Exception as e:
            print(f"Error calculating daily realized loss: {e}")
            return 0.0

    def get_failed_leg_count_last_hour(self, current_time_ms: int) -> int:
        """
        获取过去 1 小时内失败腿 (failed_leg) 的累计次数（合并模拟交易与实盘交易记录）。
        """
        since_ms = current_time_ms - 3600 * 1000
        live_query = "SELECT COUNT(*) FROM live_trades WHERE timestamp >= ? AND status = 'failed_leg'"
        paper_query = "SELECT COUNT(*) FROM paper_trades WHERE timestamp >= ? AND fill_status = 'failed_leg'"
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                
                cursor.execute(live_query, (since_ms,))
                live_count = cursor.fetchone()[0] or 0
                
                cursor.execute(paper_query, (since_ms,))
                paper_count = cursor.fetchone()[0] or 0
                
                return live_count + paper_count
        except Exception as e:
            print(f"Error getting failed leg count: {e}")
            return 0

    def get_total_open_exposure(self, current_time_ms: int) -> float:
        """
        获取当前活跃订单和未到期持仓的总敞口 (Exposure)，以 USD 估值表示。
        未到期持仓定义为：下单时间戳 + 预计到期秒数 >= 当前时间戳。
        """
        # 计算持仓和未到期活跃订单的总估值 (size * price_sum)
        query = """
            SELECT SUM(size * (yes_price + no_price)) FROM live_trades
            WHERE (timestamp + seconds_to_expiry * 1000 >= ? OR status IN ('submitted', 'open', 'pending'))
              AND status NOT IN ('cancelled', 'failed')
        """
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(query, (current_time_ms,))
                val = cursor.fetchone()[0]
                return float(val) if val is not None else 0.0
        except Exception as e:
            print(f"Error calculating open exposure: {e}")
            return 0.0

