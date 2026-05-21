import os
import yaml
from pathlib import Path
from dotenv import load_dotenv

# 加载 .env 文件
load_dotenv()

class Config:
    def __init__(self, config_path: str = "config.yaml"):
        self.config_path = Path(config_path)
        self.settings = {}
        if self.config_path.exists():
            with open(self.config_path, "r", encoding="utf-8") as f:
                self.settings = yaml.safe_load(f) or {}

        # ── markets ──────────────────────────────────────────
        markets_cfg = self.settings.get("markets", {})
        self.assets = markets_cfg.get("assets", ["BTC", "ETH"])

        # ── strategy ─────────────────────────────────────────
        strategy_cfg = self.settings.get("strategy", {})
        self.min_net_edge = strategy_cfg.get("min_net_edge", 0.005)
        self.fee_buffer = strategy_cfg.get("fee_buffer", 0.002)
        self.slippage_buffer = strategy_cfg.get("slippage_buffer", 0.002)
        self.avoid_last_seconds = strategy_cfg.get("avoid_last_seconds", 30)
        self.min_seconds_to_expiry = strategy_cfg.get("min_seconds_to_expiry", 45)
        self.latency_assumption_ms = strategy_cfg.get("latency_assumption_ms", 500)
        # 向后兼容：旧代码中 max_slippage 等同于 slippage_buffer
        self.max_slippage = self.slippage_buffer

        # ── risk ─────────────────────────────────────────────
        risk_cfg = self.settings.get("risk", {})
        self.max_order_size_limit = float(
            os.getenv("MAX_ORDER_SIZE_LIMIT", risk_cfg.get("max_order_size_usdc", 5.0))
        )
        # 向后兼容别名
        self.max_position_size_usd = self.max_order_size_limit
        self.max_order_size_per_market = float(
            os.getenv("MAX_ORDER_SIZE_PER_MARKET", risk_cfg.get("max_order_size_usdc", 5.0))
        )
        self.max_total_open_exposure = float(
            os.getenv("MAX_TOTAL_OPEN_EXPOSURE", risk_cfg.get("max_total_exposure_usdc", 25.0))
        )
        self.max_daily_loss_limit = float(
            os.getenv("MAX_DAILY_LOSS_LIMIT", risk_cfg.get("max_daily_loss_usdc", 10.0))
        )
        self.max_failed_leg_count_per_hour = int(
            os.getenv("MAX_FAILED_LEG_COUNT_PER_HOUR", risk_cfg.get("max_failed_legs_per_hour", 2))
        )
        self.stale_orderbook_threshold_seconds = float(
            risk_cfg.get("stale_orderbook_threshold_seconds", 2.0)
        )
        # 向后兼容别名
        self.stale_order_cancel_seconds = self.stale_orderbook_threshold_seconds

        # 钱包安全余额阈值 (仅从 .env 读取，YAML 中不暴露私密金融阈值)
        self.min_wallet_balance_threshold = float(
            os.getenv("MIN_WALLET_BALANCE_THRESHOLD", 10.0)
        )

        # ── execution ────────────────────────────────────────
        execution_cfg = self.settings.get("execution", {})
        yaml_dry_run = execution_cfg.get("dry_run", True)
        env_dry_run = os.getenv("DRY_RUN", "True").lower() in ("true", "1", "yes")
        # 最严格原则：只要 YAML 或 .env 任一要求 dry_run，即为 True
        self.dry_run = yaml_dry_run or env_dry_run
        self.manual_confirmation_required = execution_cfg.get("manual_confirmation_required", True)
        self.confirmation_phrase = execution_cfg.get("confirmation_phrase", "EXECUTE")

        # ── logging ──────────────────────────────────────────
        logging_cfg = self.settings.get("logging", {})
        self.sqlite_path = logging_cfg.get("sqlite_path", "data/polymarket.db")
        self.monitor_log_path = logging_cfg.get("monitor_log_path", "logs/monitor.log")
        self.report_dir = logging_cfg.get("report_dir", "reports/")

        # ── API 端点 (仅 .env) ───────────────────────────────
        self.api_url = os.getenv("POLYMARKET_API_URL", "https://clob.polymarket.com")
        self.ws_url = os.getenv("POLYMARKET_WS_URL", "wss://clob.polymarket.com/ws")

        # ── 告警渠道 (仅 .env) ───────────────────────────────
        self.telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
        self.telegram_chat_id = os.getenv("TELEGRAM_CHAT_ID")
        self.discord_webhook_url = os.getenv("DISCORD_WEBHOOK_URL")

        # ── 实盘密钥 (仅 .env，严禁日志输出) ─────────────────
        self.private_key = os.getenv("POLYMARKET_PRIVATE_KEY")
        self.api_key = os.getenv("POLYMARKET_API_KEY")
        self.api_secret = os.getenv("POLYMARKET_API_SECRET")
        self.api_passphrase = os.getenv("POLYMARKET_API_PASSPHRASE")

    def is_dry_run(self) -> bool:
        return self.dry_run

    def __repr__(self) -> str:
        # 防止打印任何密钥敏感信息
        return (
            f"<Config dry_run={self.dry_run} "
            f"assets={self.assets} "
            f"min_net_edge={self.min_net_edge} "
            f"fee_buffer={self.fee_buffer} "
            f"max_order_size={self.max_order_size_limit} "
            f"max_exposure={self.max_total_open_exposure} "
            f"max_daily_loss={self.max_daily_loss_limit}>"
        )

    def __str__(self) -> str:
        return self.__repr__()

# 全局配置实例
config = Config()
