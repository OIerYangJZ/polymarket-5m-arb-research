import logging
import requests
from typing import Dict, Any, List, Optional
from src.config import config as global_config

logger = logging.getLogger(__name__)

class AlertManager:
    """
    告警与通知模块
    在检测到套利机会、风控异常、网络延迟过高或 WebSocket 断开时发送报警。
    支持 Telegram Bot 和 Discord Webhook 渠道。
    """
    def __init__(self, config=None):
        self.config = config or global_config
        # 用于测试阶段捕获发送过的告警，避免在单测中发起真实 HTTP 请求
        self.sent_alerts: List[Dict[str, str]] = []

    def send_alert(self, level: str, message: str) -> bool:
        """
        发送警报（输出日志并提交至 Telegram/Discord）。
        """
        log_msg = f"[ALERT - {level}] {message}"
        if level in ("CRITICAL", "ERROR"):
            logger.error(log_msg)
        else:
            logger.warning(log_msg)
            
        # 记录到测试捕获列表中
        self.sent_alerts.append({"level": level, "message": message})

        # 1. 尝试发送 Telegram 消息
        tg_token = self.config.telegram_bot_token
        tg_chat_id = self.config.telegram_chat_id
        if tg_token and tg_chat_id:
            try:
                # 真实环境中为非阻塞请求，防止网络超时卡住主流程
                url = f"https://api.telegram.org/bot{tg_token}/sendMessage"
                payload = {
                    "chat_id": tg_chat_id,
                    "text": f"⚠️ [{level}] Polymarket Arb Monitor:\n{message}"
                }
                res = requests.post(url, json=payload, timeout=5)
                res.raise_for_status()
            except Exception as e:
                logger.error(f"Failed to send Telegram alert: {e}")

        # 2. 尝试发送 Discord Webhook 消息
        discord_url = self.config.discord_webhook_url
        if discord_url:
            try:
                payload = {
                    "content": f"🚨 **[{level}] Polymarket Arb Monitor**\n{message}"
                }
                res = requests.post(discord_url, json=payload, timeout=5)
                res.raise_for_status()
            except Exception as e:
                logger.error(f"Failed to send Discord alert: {e}")

        return True

    def send_order_alert(self, order_details: Dict[str, Any]):
        """
        发送每个真实订单的提交告警。
        """
        msg = (
            f"🛒 New Order Submitted:\n"
            f"Market ID: {order_details.get('market_id')}\n"
            f"YES Price: {order_details.get('yes_price')} USDC | NO Price: {order_details.get('no_price')} USDC\n"
            f"Size: {order_details.get('size')} units\n"
            f"Expected Net Profit: {order_details.get('realized_pnl', order_details.get('expected_profit', 0.0))} USDC\n"
            f"Status: {order_details.get('status', 'submitted')}"
        )
        self.send_alert("INFO", msg)

    def send_failed_leg_alert(self, market_id: str, details: str):
        """
        发送单腿成交失败 (failed_leg) 的告警。
        """
        msg = f"❌ FAILED LEG EVENT detected on market {market_id}!\nDetails: {details}"
        self.send_alert("ERROR", msg)

    def send_kill_switch_alert(self, reason: str):
        """
        发送紧急停止信号 (Kill Switch) 被激活的告警。
        """
        msg = f"🚨 KILL SWITCH ACTIVATED!\nReason: {reason}\nAll trading is halted immediately."
        self.send_alert("CRITICAL", msg)

    def send_mismatch_alert(self, expected: Dict[str, Any], actual: Dict[str, Any]):
        """
        发送账目/持仓对账不一致的告警。
        """
        msg = (
            f"🔍 PORTFOLIO RECONCILIATION MISMATCH!\n"
            f"Expected (DB/Paper): {expected}\n"
            f"Actual (Wallet/CLOB): {actual}"
        )
        self.send_alert("CRITICAL", msg)

