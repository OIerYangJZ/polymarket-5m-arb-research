"""
Polymarket 5分钟 BTC/ETH 套利模拟交易引擎 (Paper Trader)

核心规则:
1. 仅当 yes_ask + no_ask + fee_buffer + slippage_buffer < 1 时模拟买入 YES + NO
2. max_fill_size = min(yes_best_ask_size, no_best_ask_size, configured_max_order_size)
3. 不下任何真实订单
4. 所有模拟交易记录写入 SQLite paper_trades 表

执行模型 (带延迟):
1. 检测到机会后等待 latency_ms 毫秒
2. 重新检查最新订单簿
3. 根据重新检查结果判定 fill 状态:
   - full_fill:   双边都可成交
   - partial_fill: 部分成交 (某边量不足)
   - failed_leg:  单边消失或价格反转
   - skipped_after_latency: 延迟后机会已完全消失

用法:
    python -m src.paper_trade --duration-minutes 60 --latency-ms 500
"""

import logging
import time
from typing import Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════
# 纯函数计算层 — 方便单元测试直接调用
# ═══════════════════════════════════════════════════════════════

# Fill 状态常量
FILL_FULL = "full_fill"
FILL_PARTIAL = "partial_fill"
FILL_FAILED_LEG = "failed_leg"
FILL_SKIPPED = "skipped_after_latency"


def calculate_net_edge(
    yes_ask: float,
    no_ask: float,
    fee_buffer: float,
    slippage_buffer: float
) -> Tuple[float, float, float]:
    """
    计算套利的 gross / net edge。

    Returns:
        (gross_edge, net_edge, total_cost)
    """
    gross_sum = yes_ask + no_ask
    gross_edge = 1.0 - gross_sum
    total_cost = fee_buffer + slippage_buffer
    net_edge = gross_edge - total_cost
    return gross_edge, net_edge, total_cost


def calculate_max_fill_size(
    yes_ask_size: float,
    no_ask_size: float,
    configured_max_order_size: float
) -> float:
    """
    取三者中的最小值作为可执行的最大下单量。
    """
    return min(yes_ask_size, no_ask_size, configured_max_order_size)


def should_trade(
    yes_ask: float,
    no_ask: float,
    fee_buffer: float,
    slippage_buffer: float,
    seconds_to_expiry: float,
    min_seconds_to_expiry: float = 30.0,
    min_fill_size: float = 1.0,
    yes_ask_size: float = 0.0,
    no_ask_size: float = 0.0,
    configured_max_order_size: float = 100.0,
    min_net_edge: float = 0.0
) -> Tuple[bool, str]:
    """
    判定是否应该执行模拟交易。
    """
    gross_edge, net_edge, total_cost = calculate_net_edge(
        yes_ask, no_ask, fee_buffer, slippage_buffer
    )

    if net_edge <= min_net_edge:
        return False, f"Net edge 不足 ({net_edge:.4f} <= {min_net_edge:.4f})"

    if seconds_to_expiry < min_seconds_to_expiry:
        return False, f"即将到期 ({seconds_to_expiry:.0f}s < {min_seconds_to_expiry:.0f}s)"

    fill_size = calculate_max_fill_size(
        yes_ask_size, no_ask_size, configured_max_order_size
    )
    if fill_size < min_fill_size:
        return False, f"可执行量过小 ({fill_size:.2f} < {min_fill_size:.2f})"

    return True, "通过全部检查"


def evaluate_after_latency(
    original_yes_ask: float,
    original_no_ask: float,
    new_yes_ask: Optional[float],
    new_no_ask: Optional[float],
    new_yes_ask_size: float,
    new_no_ask_size: float,
    fee_buffer: float,
    slippage_buffer: float,
    min_fill_size: float,
    configured_max_order_size: float
) -> Tuple[str, Optional[float], Optional[float], float]:
    """
    在延迟等待后重新评估行情，判定成交状态。

    Returns:
        (fill_status, actual_yes_ask, actual_no_ask, actual_fill_size)
    """
    # 情况1: 任一边的 ask 完全消失
    if new_yes_ask is None and new_no_ask is None:
        return FILL_SKIPPED, None, None, 0.0

    if new_yes_ask is None or new_no_ask is None:
        # 一边还有，一边没了 → failed_leg
        return FILL_FAILED_LEG, new_yes_ask, new_no_ask, 0.0

    # 情况2: 双边都还在，重新计算 net_edge
    gross_edge, net_edge, _ = calculate_net_edge(
        new_yes_ask, new_no_ask, fee_buffer, slippage_buffer
    )

    if net_edge <= 0:
        # 价格变动导致净利消失
        return FILL_SKIPPED, new_yes_ask, new_no_ask, 0.0

    # 情况3: 检查新的可用量
    fill_size = calculate_max_fill_size(
        new_yes_ask_size, new_no_ask_size, configured_max_order_size
    )

    if fill_size < min_fill_size:
        return FILL_SKIPPED, new_yes_ask, new_no_ask, 0.0

    # 情况4: 量够但比原始的少很多 → partial_fill
    original_fill = calculate_max_fill_size(
        new_yes_ask_size, new_no_ask_size, configured_max_order_size
    )

    # 如果某一边的量不足原始一半，标记为 partial
    if new_yes_ask_size < min_fill_size or new_no_ask_size < min_fill_size:
        return FILL_PARTIAL, new_yes_ask, new_no_ask, fill_size

    return FILL_FULL, new_yes_ask, new_no_ask, fill_size


class PaperTrader:
    """
    模拟交易执行器 (Paper Trader)
    仅在内存中模拟订单撮合，计算收益，不产生任何真实网络交易请求。
    支持可配置的执行延迟与行情重检。
    """
    def __init__(
        self,
        initial_balance: float = 1000.0,
        fee_buffer: float = 0.002,
        slippage_buffer: float = 0.002,
        max_order_size: float = 100.0,
        min_seconds_to_expiry: float = 30.0,
        min_fill_size: float = 1.0,
        latency_ms: float = 500.0,
        min_net_edge: float = 0.005,
        dry_run: bool = True
    ):
        self.initial_balance = initial_balance
        self.balance = initial_balance
        self.peak_balance = initial_balance
        self.positions: Dict[str, float] = {}
        self.trade_history: List[Dict] = []
        self.dry_run = dry_run

        # 策略参数
        self.fee_buffer = fee_buffer
        self.slippage_buffer = slippage_buffer
        self.max_order_size = max_order_size
        self.min_seconds_to_expiry = min_seconds_to_expiry
        self.min_fill_size = min_fill_size
        self.latency_ms = latency_ms
        self.min_net_edge = min_net_edge

        # 统计指标
        self.gross_pnl = 0.0
        self.net_pnl = 0.0
        self.failed_leg_count = 0
        self.opportunities_detected = 0
        self.opportunities_missed = 0
        self._edge_values: List[float] = []
        self._drawdown_low = initial_balance

        if not self.dry_run:
            logger.warning("警告: PaperTrader 初始化为非 DRY_RUN。在研究阶段，依然禁止任何实盘交易接口。")

    @property
    def average_edge(self) -> float:
        if not self._edge_values:
            return 0.0
        return sum(self._edge_values) / len(self._edge_values)

    @property
    def max_drawdown(self) -> float:
        return self.peak_balance - self._drawdown_low

    @property
    def capital_utilization(self) -> float:
        if self.initial_balance <= 0:
            return 0.0
        return (self.initial_balance - self.balance) / self.initial_balance

    def _update_peak_and_drawdown(self):
        if self.balance > self.peak_balance:
            self.peak_balance = self.balance
        if self.balance < self._drawdown_low:
            self._drawdown_low = self.balance

    def evaluate_and_trade(
        self,
        market_id: str,
        yes_ask: float,
        no_ask: float,
        yes_ask_size: float,
        no_ask_size: float,
        seconds_to_expiry: float,
        recheck_fn: Optional[Callable] = None
    ) -> Optional[Dict]:
        """
        评估行情并决定是否执行模拟交易（含延迟重检）。

        recheck_fn: 可选的回调函数，在延迟后调用以获取最新行情。
            签名: () -> (new_yes_ask, new_yes_ask_size, new_no_ask, new_no_ask_size)
            如果为 None，则使用原始价格（无延迟模拟）。
        """
        # 1. 初始决策
        do_trade, reason = should_trade(
            yes_ask=yes_ask, no_ask=no_ask,
            fee_buffer=self.fee_buffer, slippage_buffer=self.slippage_buffer,
            seconds_to_expiry=seconds_to_expiry,
            min_seconds_to_expiry=self.min_seconds_to_expiry,
            min_fill_size=self.min_fill_size,
            yes_ask_size=yes_ask_size, no_ask_size=no_ask_size,
            configured_max_order_size=self.max_order_size,
            min_net_edge=self.min_net_edge
        )

        if not do_trade:
            logger.debug(f"市场 {market_id}: 不交易 — {reason}")
            return None

        self.opportunities_detected += 1

        # 2. 模拟执行延迟
        if self.latency_ms > 0:
            time.sleep(self.latency_ms / 1000.0)

        # 3. 延迟后重新检查行情
        actual_yes_ask = yes_ask
        actual_yes_ask_size = yes_ask_size
        actual_no_ask = no_ask
        actual_no_ask_size = no_ask_size
        fill_status = FILL_FULL

        if recheck_fn is not None:
            new_ya, new_yas, new_na, new_nas = recheck_fn()
            fill_status, actual_yes_ask, actual_no_ask, fill_size = evaluate_after_latency(
                original_yes_ask=yes_ask,
                original_no_ask=no_ask,
                new_yes_ask=new_ya,
                new_no_ask=new_na,
                new_yes_ask_size=new_yas,
                new_no_ask_size=new_nas,
                fee_buffer=self.fee_buffer,
                slippage_buffer=self.slippage_buffer,
                min_fill_size=self.min_fill_size,
                configured_max_order_size=self.max_order_size
            )

            if fill_status == FILL_SKIPPED:
                self.opportunities_missed += 1
                logger.info(f"⏭ 市场 {market_id}: 延迟后机会消失 (skipped_after_latency)")
                return self._record_trade(
                    market_id, yes_ask, no_ask, 0.0, 0.0, 0.0,
                    0.0, 0.0, 0.0, seconds_to_expiry, FILL_SKIPPED
                )

            if fill_status == FILL_FAILED_LEG:
                self.failed_leg_count += 1
                self.opportunities_missed += 1
                logger.warning(f"❌ 市场 {market_id}: 单腿失败 (failed_leg)")
                return self._record_trade(
                    market_id, yes_ask, no_ask, 0.0, 0.0, 0.0,
                    0.0, 0.0, 0.0, seconds_to_expiry, FILL_FAILED_LEG
                )

            actual_yes_ask_size = new_yas if new_yas is not None else 0.0
            actual_no_ask_size = new_nas if new_nas is not None else 0.0
        else:
            fill_size = calculate_max_fill_size(
                actual_yes_ask_size, actual_no_ask_size, self.max_order_size
            )

        # 4. 使用更新后的价格计算
        gross_edge, net_edge, total_cost = calculate_net_edge(
            actual_yes_ask, actual_no_ask, self.fee_buffer, self.slippage_buffer
        )
        if recheck_fn is None:
            fill_size = calculate_max_fill_size(
                actual_yes_ask_size, actual_no_ask_size, self.max_order_size
            )

        # 余额检查
        total_outlay = (actual_yes_ask + actual_no_ask) * fill_size
        if total_outlay > self.balance:
            fill_size = self.balance / (actual_yes_ask + actual_no_ask)
            if fill_size < self.min_fill_size:
                self.opportunities_missed += 1
                return None

        estimated_fee = self.fee_buffer * fill_size
        estimated_slippage = self.slippage_buffer * fill_size
        expected_profit = net_edge * fill_size

        # 5. 执行模拟交易
        cost = (actual_yes_ask + actual_no_ask) * fill_size
        self.balance -= cost

        # 到期时 YES+NO = 1.0，所以到期收益 = fill_size * 1.0
        gross_profit = fill_size * 1.0 - cost
        net_profit = expected_profit

        self.gross_pnl += gross_profit
        self.net_pnl += net_profit
        self._edge_values.append(net_edge)
        self._update_peak_and_drawdown()

        trade = self._record_trade(
            market_id, actual_yes_ask, actual_no_ask, fill_size,
            gross_edge, net_edge, estimated_fee, estimated_slippage,
            expected_profit, seconds_to_expiry, fill_status
        )

        logger.info(
            f"✅ [{fill_status}] 市场: {market_id} | "
            f"YES@{actual_yes_ask:.3f} + NO@{actual_no_ask:.3f} | "
            f"数量: {fill_size:.1f} | 净利: {net_edge:.4f} | "
            f"预期收益: {expected_profit:.4f} USDC"
        )

        return trade

    def _record_trade(
        self, market_id, yes_price, no_price, size,
        gross_edge, net_edge, estimated_fee, estimated_slippage,
        expected_profit, seconds_to_expiry, fill_status
    ) -> Dict:
        trade = {
            "timestamp": int(time.time() * 1000),
            "market_id": market_id,
            "yes_price": yes_price,
            "no_price": no_price,
            "size": size,
            "gross_edge": gross_edge,
            "net_edge": net_edge,
            "estimated_fee": estimated_fee,
            "estimated_slippage": estimated_slippage,
            "expected_profit": expected_profit,
            "seconds_to_expiry": seconds_to_expiry,
            "fill_status": fill_status,
            "latency_ms": self.latency_ms
        }
        self.trade_history.append(trade)
        return trade

    def place_mock_order(self, token_id: str, side: str, price: float, size: float) -> Optional[Dict]:
        """
        兼容旧接口: 在模拟环境模拟下达单边订单。
        """
        logger.info(f"[模拟交易模式 - DRY_RUN={self.dry_run}] 尝试下单: {side} {size} 份 {token_id} @ {price}")
        cost = price * size
        if side == "buy":
            if self.balance < cost:
                logger.error("模拟交易失败: 余额不足。")
                return None
            self.balance -= cost
            self.positions[token_id] = self.positions.get(token_id, 0.0) + size
        elif side == "sell":
            current_pos = self.positions.get(token_id, 0.0)
            if current_pos < size:
                logger.error("模拟交易失败: 持仓不足。")
                return None
            self.balance += cost
            self.positions[token_id] = current_pos - size

        trade = {
            "timestamp": int(time.time()),
            "token_id": token_id,
            "side": side,
            "price": price,
            "size": size,
            "cost": cost,
            "dry_run": self.dry_run
        }
        self.trade_history.append(trade)
        return trade

    def get_portfolio_value(self, current_prices: Dict[str, float]) -> float:
        portfolio_value = self.balance
        for token_id, size in self.positions.items():
            price = current_prices.get(token_id, 0.0)
            portfolio_value += size * price
        return portfolio_value

    def get_metrics(self) -> Dict:
        """
        返回完整的模拟交易统计指标。
        """
        arb_trades = [t for t in self.trade_history if "fill_status" in t]
        filled_trades = [t for t in arb_trades if t["fill_status"] in (FILL_FULL, FILL_PARTIAL)]

        return {
            "total_trades": len(self.trade_history),
            "filled_trades": len(filled_trades),
            "full_fill_count": sum(1 for t in arb_trades if t["fill_status"] == FILL_FULL),
            "partial_fill_count": sum(1 for t in arb_trades if t["fill_status"] == FILL_PARTIAL),
            "failed_leg_count": self.failed_leg_count,
            "skipped_after_latency_count": sum(1 for t in arb_trades if t["fill_status"] == FILL_SKIPPED),
            "opportunities_detected": self.opportunities_detected,
            "opportunities_missed": self.opportunities_missed,
            "gross_pnl": self.gross_pnl,
            "net_pnl": self.net_pnl,
            "average_edge": self.average_edge,
            "max_drawdown": self.max_drawdown,
            "capital_utilization": self.capital_utilization,
            "remaining_balance": self.balance,
            "latency_ms": self.latency_ms
        }

    # Backward-compatible alias
    def get_summary(self) -> Dict:
        return self.get_metrics()
