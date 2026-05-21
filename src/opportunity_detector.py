import logging
from typing import Dict, List, Optional
from src.orderbook import OrderBook

logger = logging.getLogger(__name__)

class OpportunityDetector:
    """
    套利机会检测算法模块
    比对不同市场 (如 BTC YES 和 BTC NO, 或不同到期时间的 5m 市场) 之间的定价差，寻找套利机会。
    """
    def __init__(self, min_spread: float = 0.005):
        self.min_spread = min_spread

    def check_arbitrage(self, yes_book: OrderBook, no_book: OrderBook) -> Optional[Dict]:
        """
        根据 YES 订单簿与 NO 订单簿计算是否存在反向套利空间（理论上 YES 价格 + NO 价格 应该等于 1.0）。
        如果不等于 1.0 且扣除摩擦后仍有利润，则触发套利信号。
        """
        best_bid_yes, best_ask_yes = yes_book.get_best_bid_ask()
        best_bid_no, best_ask_no = no_book.get_best_bid_ask()

        if not all([best_bid_yes, best_ask_yes, best_bid_no, best_ask_no]):
            return None

        # 示例：检测 YES + NO 价格之和是否小于 1.0 的购买机会
        # 比如可以以 0.48 买 YES，0.50 买 NO，总成本 0.98，到期必得 1.00，无风险套利 0.02
        combined_cost = best_ask_yes + best_ask_no
        if combined_cost < 1.0 - self.min_spread:
            profit = 1.0 - combined_cost
            logger.info(f"发现套利机会! YES卖价: {best_ask_yes}, NO卖价: {best_ask_no}, 总成本: {combined_cost}, 预期利润: {profit}")
            return {
                "type": "YES_NO_CONVERGENCE",
                "yes_price": best_ask_yes,
                "no_price": best_ask_no,
                "cost": combined_cost,
                "expected_profit": profit,
            }
        
        return None
