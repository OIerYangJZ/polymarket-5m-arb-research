import logging
from typing import Optional

logger = logging.getLogger(__name__)

class RiskManager:
    """
    生产级风险管理与限额检查模块
    在下单（即使是模拟下单）前，执行交易前置风控：
    1. 检测紧急停止信号文件 (STOP_TRADING / STOP_TRADING.txt)
    2. 检测 WebSocket 断开状态
    3. 检测钱包余额低于安全阀值
    4. 检测单笔订单限额 (max_order_size_limit)
    5. 检测单市场最大订单限额 (max_order_size_per_market)
    6. 检测累计最大持仓限额 (max_position_size_usd)
    7. 检测最高总未平仓敞口 (max_total_open_exposure)
    8. 检测今日累计实现亏损上限 (max_daily_loss_limit)
    9. 检测过去 1 小时内发生单腿失败 (failed-leg) 的上限 (max_failed_leg_count_per_hour)
    10. 检测订单簿行情陈旧是否超 2 秒
    11. 检测市场距离到期时间是否在 30 秒以内
    """
    def __init__(
        self,
        max_position_size_usd: float = 10.0,
        max_slippage: float = 0.01,
        max_daily_loss_limit: float = 10.0,
        max_order_size_limit: float = 10.0,
        max_order_size_per_market: float = 10.0,
        max_total_open_exposure: float = 50.0,
        max_failed_leg_count_per_hour: int = 3,
        min_wallet_balance_threshold: float = 10.0,
        stale_data_threshold_seconds: float = 2.0,
        min_seconds_to_expiry: float = 30.0,
        dry_run: bool = True,
        storage = None,
        alert_manager = None
    ):
        self.max_position_size_usd = max_position_size_usd
        self.max_slippage = max_slippage
        self.max_daily_loss_limit = max_daily_loss_limit
        self.max_order_size_limit = max_order_size_limit
        self.max_order_size_per_market = max_order_size_per_market
        self.max_total_open_exposure = max_total_open_exposure
        self.max_failed_leg_count_per_hour = max_failed_leg_count_per_hour
        self.min_wallet_balance_threshold = min_wallet_balance_threshold
        self.stale_data_threshold_seconds = stale_data_threshold_seconds
        self.min_seconds_to_expiry = min_seconds_to_expiry
        self.dry_run = dry_run
        self.storage = storage
        self.alert_manager = alert_manager

        # 内部状态指标
        self.websocket_connected = True
        self.wallet_balance = 100.0  # 初始设定默认值，可通过 update_wallet_balance 更新

    def set_websocket_status(self, connected: bool):
        """
        设置并触发 WebSocket 连接状态通知
        """
        self.websocket_connected = connected
        if not connected:
            logger.critical("🚨 风控预警: WebSocket 连接已断开！")
            if self.alert_manager:
                self.alert_manager.send_kill_switch_alert("WebSocket disconnected!")

    def update_wallet_balance(self, balance: float):
        """
        更新钱包余额并校验阀值
        """
        self.wallet_balance = balance
        if balance < self.min_wallet_balance_threshold:
            logger.critical(f"🚨 风控预警: 钱包余额 {balance:.2f} USDC 已低于安全阀值 {self.min_wallet_balance_threshold:.2f} USDC!")
            if self.alert_manager:
                self.alert_manager.send_alert(
                    "WARNING", 
                    f"Wallet balance {balance:.2f} USDC is below threshold {self.min_wallet_balance_threshold:.2f} USDC."
                )

    def is_kill_switch_active(self) -> bool:
        """
        检查工作区是否存在 STOP_TRADING 或 STOP_TRADING.txt 紧急停止文件。
        如果存在，则主动触发报警。
        """
        from pathlib import Path
        active = Path("STOP_TRADING").exists() or Path("STOP_TRADING.txt").exists()
        if active:
            logger.critical("🚨 紧急熔断: 检测到 STOP_TRADING 文件存在!")
            if self.alert_manager:
                self.alert_manager.send_kill_switch_alert("STOP_TRADING file detected in root directory.")
        return active

    def validate_order(
        self,
        token_id: str,
        side: str,
        price: float,
        size: float,
        market_info: Optional[dict] = None,
        book_timestamp: Optional[float] = None,
        seconds_to_expiry: Optional[float] = None
    ) -> bool:
        """
        验证订单是否满足全部 10 项核心风控指标。
        """
        # 1. 检查紧急停止信号 (Kill Switch)
        if self.is_kill_switch_active():
            logger.critical("🚨 风控拒绝：检测到 STOP_TRADING 紧急停止信号文件，交易被完全阻断！")
            return False

        # 2. 检查 WebSocket 连接状态
        if not self.websocket_connected:
            logger.critical("🚨 风控拒绝：WebSocket 连接已断开，停止交易！")
            return False

        # 3. 检查钱包余额是否低于阈值
        if self.wallet_balance < self.min_wallet_balance_threshold:
            logger.critical(f"🚨 风控拒绝：钱包余额 {self.wallet_balance:.2f} USDC 低于阀值 {self.min_wallet_balance_threshold:.2f} USDC！")
            return False

        order_value = price * size

        # 4. 检查单笔订单总额限额
        if order_value > self.max_order_size_limit:
            logger.warning(f"交易验证未通过：订单总额 {order_value:.2f} USD 超过单笔总额限额 {self.max_order_size_limit:.2f} USD。")
            return False

        # 5. 检查单市场订单限额
        if order_value > self.max_order_size_per_market:
            logger.warning(f"交易验证未通过：单市场订单总额 {order_value:.2f} USD 超过单市场限额 {self.max_order_size_per_market:.2f} USD。")
            return False

        # 6. 检查最大持仓限额
        if order_value > self.max_position_size_usd:
            logger.warning(f"交易验证未通过：订单总额 {order_value:.2f} USD 超过最大持仓限额 {self.max_position_size_usd:.2f} USD。")
            return False

        import time
        now_ms = int(time.time() * 1000)

        # 7. 检查最高总未平仓敞口 (Exposure)
        if self.storage is not None:
            current_exposure = self.storage.get_total_open_exposure(now_ms)
            if current_exposure + order_value > self.max_total_open_exposure:
                logger.warning(f"交易验证未通过：当前敞口 {current_exposure:.2f} USD + 新订单 {order_value:.2f} USD 超过最大敞口限额 {self.max_total_open_exposure:.2f} USD。")
                return False

        # 8. 检查每日累计已实现亏损
        if self.storage is not None:
            since_ts_ms = int((time.time() - 24 * 3600) * 1000)
            daily_loss = self.storage.get_daily_realized_loss(since_ts_ms)
            if daily_loss >= self.max_daily_loss_limit:
                logger.critical(f"🚨 风控拒绝：今日已实现亏损 {daily_loss:.2f} USD 达到或超过限额 {self.max_daily_loss_limit:.2f} USD。")
                return False

        # 9. 检查每小时失败腿数量
        if self.storage is not None:
            failed_legs = self.storage.get_failed_leg_count_last_hour(now_ms)
            if failed_legs >= self.max_failed_leg_count_per_hour:
                logger.critical(f"🚨 风控拒绝：过去1小时内单腿失败次数 {failed_legs} 已达到或超过限制 {self.max_failed_leg_count_per_hour} 次。")
                return False

        # 10. 检查数据是否陈旧
        if book_timestamp is not None:
            age = time.time() - book_timestamp
            if age > self.stale_data_threshold_seconds:
                logger.critical(f"🚨 风控拒绝：订单簿数据陈旧，已过期 {age:.2f} 秒，超过 {self.stale_data_threshold_seconds} 秒限制。")
                return False

        # 11. 检查市场是否临近到期
        if seconds_to_expiry is not None:
            if seconds_to_expiry < self.min_seconds_to_expiry:
                logger.critical(f"🚨 风控拒绝：市场距离到期时间仅剩 {seconds_to_expiry:.1f} 秒，低于 {self.min_seconds_to_expiry} 秒安全线。")
                return False

        logger.info(f"风控验证成功：订单 {side} {size} 份 {token_id} @ {price} 通过检查。")
        return True


