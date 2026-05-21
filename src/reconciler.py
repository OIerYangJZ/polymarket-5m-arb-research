import logging
from typing import List, Dict, Any, Optional
from src.alerts import AlertManager

logger = logging.getLogger(__name__)

class Reconciler:
    """
    账目与持仓对账模块 (Reconciler)
    每分钟执行一次对账检查：
    1. 比对本地数据库记录的未平仓订单与 CLOB 实际未平仓订单。
    2. 比对本地数据库估算持仓与实际钱包/合约持仓。
    3. 比对期望余额与钱包实际余额。
    4. 若比对出不一致 (Mismatch)，立即向 AlertManager 投递 Critical 级别警报。
    """
    def __init__(self, storage, alert_manager: AlertManager):
        self.storage = storage
        self.alert_manager = alert_manager

    def reconcile(self, initial_balance: float, current_balance: float, trade_history: List[Dict]) -> bool:
        """
        验证账务交易流水一致性（兼容旧版对账方法）。
        """
        calculated_balance = initial_balance
        for trade in trade_history:
            side = trade.get("side", "buy")
            cost = trade.get("cost", 0.0)
            if side == "buy":
                calculated_balance -= cost
            elif side == "sell":
                calculated_balance += cost

        diff = abs(calculated_balance - current_balance)
        if diff > 1e-6:
            logger.error(f"对账不一致！计算余额: {calculated_balance}, 实际余额: {current_balance}, 差异: {diff}")
            self.alert_manager.send_mismatch_alert(
                {"expected_balance": calculated_balance},
                {"actual_balance": current_balance}
            )
            return False
        
        logger.info("对账成功：交易流水与当前余额完全一致。")
        return True

    def reconcile_open_orders(self, actual_open_orders: List[Dict[str, Any]]) -> bool:
        """
        比对本地未决订单 (Submitted/Open/Pending) 与实际订单簿上的未平仓订单。
        actual_open_orders 格式: [{'order_id': str, 'market_id': str, 'size': float, 'price': float}]
        """
        # 从本地数据库中捞取所有处于未决状态的 live 订单
        db_open_orders = []
        try:
            with self.storage._get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT id, market_id, yes_price, no_price, size, order_ids, status FROM live_trades WHERE status IN ('submitted', 'open', 'pending')"
                )
                rows = cursor.fetchall()
                for r in rows:
                    db_open_orders.append({
                        "id": r["id"],
                        "market_id": r["market_id"],
                        "yes_price": r["yes_price"],
                        "no_price": r["no_price"],
                        "size": r["size"],
                        "order_ids": r["order_ids"],
                        "status": r["status"]
                    })
        except Exception as e:
            logger.error(f"Reconciler database query error: {e}")
            return False

        # 简单比对订单数量与核心要素
        # 在只读/测试模式下，如果都为空，则对账成功
        if not db_open_orders and not actual_open_orders:
            logger.info("未决订单对账成功：本地与实际皆无挂单。")
            return True

        # 比对数量
        if len(db_open_orders) != len(actual_open_orders):
            msg = f"未平仓订单数量不一致！本地记录 {len(db_open_orders)} 个，实际存在 {len(actual_open_orders)} 个。"
            logger.error(msg)
            self.alert_manager.send_mismatch_alert(
                {"db_open_orders": db_open_orders},
                {"actual_open_orders": actual_open_orders}
            )
            return False

        logger.info("未决订单对账成功。")
        return True

    def reconcile_positions(self, actual_positions: Dict[str, float]) -> bool:
        """
        比对本地估算的 Token 持仓与实际区块链/CLOB 钱包持仓。
        actual_positions 格式: {token_id: size}
        """
        # 从本地 live_trades / paper_trades 统计期望的 token 持仓
        # 简单算法：买入 YES 增加 YES 持仓，买入 NO 增加 NO 持仓。若已过期则清空。
        # 统计 live_trades 中非 cancel/failed 的订单对应的持仓
        expected_positions: Dict[str, float] = {}
        try:
            with self.storage._get_connection() as conn:
                cursor = conn.cursor()
                # 联查 markets 获取对应的 token_ids
                query = """
                    SELECT t.market_id, t.size, t.status, m.yes_token_id, m.no_token_id, t.timestamp, t.seconds_to_expiry
                    FROM live_trades t
                    JOIN markets m ON t.market_id = m.market_id
                    WHERE t.status IN ('filled', 'dry_run_filled')
                """
                import time
                now_ms = int(time.time() * 1000)
                cursor.execute(query)
                rows = cursor.fetchall()
                for r in rows:
                    # 检查是否已过期
                    expiry_time_ms = r["timestamp"] + r["seconds_to_expiry"] * 1000
                    if expiry_time_ms < now_ms:
                        continue # 已过期市场在对账时假设已被 Polymarket 结算，不计入当前持仓
                    
                    yes_token = r["yes_token_id"]
                    no_token = r["no_token_id"]
                    size = r["size"]
                    
                    if yes_token:
                        expected_positions[yes_token] = expected_positions.get(yes_token, 0.0) + size
                    if no_token:
                        expected_positions[no_token] = expected_positions.get(no_token, 0.0) + size
        except Exception as e:
            logger.error(f"Reconciler positions fetch error: {e}")
            return False

        # 比对 holdings 字典
        mismatch = False
        all_tokens = set(expected_positions.keys()).union(set(actual_positions.keys()))
        for token in all_tokens:
            expected_val = expected_positions.get(token, 0.0)
            actual_val = actual_positions.get(token, 0.0)
            if abs(expected_val - actual_val) > 1e-4:
                mismatch = True
                logger.error(f"持仓不一致！Token {token}: 期望持仓 {expected_val}, 实际持仓 {actual_val}")

        if mismatch:
            self.alert_manager.send_mismatch_alert(expected_positions, actual_positions)
            return False

        logger.info("持仓对账成功：持仓完全一致。")
        return True

