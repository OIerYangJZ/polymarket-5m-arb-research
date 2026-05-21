import logging
import time
from typing import Dict, Any, Optional
from src.config import config as global_config
from src.storage import StorageManager
from src.risk_manager import RiskManager

logger = logging.getLogger(__name__)

class LiveTrader:
    """
    实盘交易模块 (手动确认模式)
    
    安全第一设计:
    1. DRY_RUN 默认为 True，只有手动关闭且有 .env 凭证时才尝试连接交易所。
    2. DRY_RUN=True 时，绝对不会提交任何真实订单，甚至不加载私钥。
    3. 每次下单前进行 RiskManager 风控检查 (单笔限额、每日亏损限额、STOP_TRADING 紧急文件断路器)。
    4. 每次下单前在终端输出详细订单信息并强制要求人工输入 EXECUTE 确认。
    """
    def __init__(self, config=None, storage=None, risk_manager=None, dry_run=None, alert_manager=None):
        self.config = config or global_config
        if dry_run is not None:
            self.config.dry_run = dry_run
        self.storage = storage
        from src.alerts import AlertManager
        self.alert_manager = alert_manager or AlertManager(self.config)
        self.risk_manager = risk_manager or RiskManager(
            max_position_size_usd=self.config.max_position_size_usd,
            max_slippage=self.config.max_slippage,
            max_daily_loss_limit=self.config.max_daily_loss_limit,
            max_order_size_limit=self.config.max_order_size_limit,
            max_order_size_per_market=self.config.max_order_size_per_market,
            max_total_open_exposure=self.config.max_total_open_exposure,
            max_failed_leg_count_per_hour=self.config.max_failed_leg_count_per_hour,
            min_wallet_balance_threshold=self.config.min_wallet_balance_threshold,
            stale_data_threshold_seconds=self.config.stale_orderbook_threshold_seconds,
            min_seconds_to_expiry=self.config.avoid_last_seconds,
            dry_run=self.config.dry_run,
            storage=self.storage,
            alert_manager=self.alert_manager
        )

        # 实盘验证
        self.account = None
        self.address = None
        
        if not self.config.dry_run:
            self._initialize_client()
        else:
            logger.warning("LiveTrader 已初始化。当前处于 DRY_RUN 模拟状态下，不会发生真实下单。")

    def _initialize_client(self):
        """
        初始化 Polymarket CLOB 客户端（仅在 dry_run=False 时调用）
        """
        # 检查密钥是否完整
        if not all([self.config.private_key, self.config.api_key, self.config.api_secret, self.config.api_passphrase]):
            raise ValueError(
                "错误: 实盘交易缺少必要的 API 证书。请在 .env 中设置:\n"
                "POLYMARKET_PRIVATE_KEY, POLYMARKET_API_KEY, POLYMARKET_API_SECRET, POLYMARKET_API_PASSPHRASE"
            )

        try:
            from eth_account import Account
        except ImportError:
            raise ImportError(
                "未找到以太坊签名库。要在实盘模式下运行，请运行: pip install web3 eth-account"
            )

        try:
            self.account = Account.from_key(self.config.private_key)
            self.address = self.account.address
            logger.info("实盘交易账户初始化成功，钱包地址: %s", self.address)
        except Exception as e:
            # 绝对不要包含密钥本身在错误日志或异常中
            raise ValueError(f"私钥加载失败，请检查私钥格式。错误: {e}")

    def cancel_stale_orders(self, age_seconds: float) -> int:
        """
        撤单陈旧的未决订单。如果订单存活时间超过 age_seconds 秒，则发起撤单。
        返回撤单数量。
        """
        logger.info(f"正在扫描并撤单存活时间超过 {age_seconds} 秒的陈旧订单...")
        cancelled_count = 0
        if self.config.dry_run:
            # 模拟环境：从数据库中查找处于 pending/submitted 状态的陈旧 live 订单，并将其状态修改为 cancelled
            try:
                import time
                now_ms = int(time.time() * 1000)
                cutoff_ms = now_ms - int(age_seconds * 1000)
                if self.storage:
                    with self.storage._get_connection() as conn:
                        cursor = conn.cursor()
                        cursor.execute(
                            "SELECT id, order_ids FROM live_trades WHERE status IN ('submitted', 'open', 'pending') AND timestamp < ?",
                            (cutoff_ms,)
                        )
                        rows = cursor.fetchall()
                        for r in rows:
                            cursor.execute("UPDATE live_trades SET status = 'cancelled' WHERE id = ?", (r["id"],))
                            logger.info(f"[DRY_RUN] 撤消陈旧订单：ID={r['id']}, OrderIDs={r['order_ids']}")
                            cancelled_count += 1
                        conn.commit()
            except Exception as e:
                logger.error(f"Error checking stale orders in dry run database: {e}")
        else:
            # 实盘环境：需要从 Polymarket CLOB API 获取所有活跃挂单并执行 DELETE 请求
            import requests
            import time
            try:
                # 示例 API 请求
                url = f"{self.config.api_url}/orders"
                headers = {
                    "POLY-API-KEY": self.config.api_key,
                    "POLY-SIGNATURE": "...",
                    "POLY-TIMESTAMP": str(int(time.time())),
                    "POLY-PASSPHRASE": self.config.api_passphrase
                }
                res = requests.get(url, headers=headers, timeout=5)
                if res.status_code == 200:
                    open_orders = res.json()
                    now = time.time()
                    for order in open_orders:
                        # 检查订单创建时间是否超过阀值
                        created_at = float(order.get("created_at", now))
                        if now - created_at > age_seconds:
                            order_id = order.get("orderID")
                            # 发起 DELETE 撤单请求
                            del_url = f"{self.config.api_url}/order"
                            # 在实际交互中需要签名 delete payload
                            del_res = requests.delete(del_url, json={"orderID": order_id}, headers=headers, timeout=5)
                            if del_res.status_code == 200:
                                logger.info(f"实盘撤单陈旧挂单成功：OrderID={order_id}")
                                cancelled_count += 1
            except Exception as e:
                logger.error(f"实盘撤销陈旧挂单发生异常: {e}")

        return cancelled_count

    def place_arbitrage_orders(
        self,
        market_info: dict,
        yes_price: float,
        no_price: float,
        size: float,
        expected_profit: float,
        book_timestamp: Optional[float] = None,
        seconds_to_expiry: Optional[float] = None
    ) -> bool:
        """
        执行套利下单流程（包含风控、提案打印、终端人工确认及实盘/干跑分支）。
        """
        # 1. 风控校验
        yes_token = market_info.get("yes_token_id", "")
        no_token = market_info.get("no_token_id", "")

        if not self.risk_manager.validate_order(
            yes_token, "buy", yes_price, size, 
            market_info=market_info, 
            book_timestamp=book_timestamp, 
            seconds_to_expiry=seconds_to_expiry
        ):
            logger.warning("YES 订单风控校验未通过，放弃套利交易。")
            return False

        if not self.risk_manager.validate_order(
            no_token, "buy", no_price, size, 
            market_info=market_info, 
            book_timestamp=book_timestamp, 
            seconds_to_expiry=seconds_to_expiry
        ):
            logger.warning("NO 订单风控校验未通过，放弃套利交易。")
            return False

        # 2. 打印套利提案 (Proposed orders)
        print("\n" + "=" * 60)
        print("🚨 待确认实盘套利订单提案 (PROPOSED LIVE ARBITRAGE ORDER)")
        print("=" * 60)
        print(f"市场 (Market):         {market_info.get('slug')} (ID: {market_info.get('market_id')})")
        print(f"YES Token ID:        {yes_token}")
        print(f"NO Token ID:         {no_token}")
        print(f"YES 买入 Ask 价格:    {yes_price:.4f} USDC")
        print(f"NO 买入 Ask 价格:     {no_price:.4f} USDC")
        print(f"双边价格总和 (Sum):    {yes_price + no_price:.4f} USDC")
        print(f"下单大小 (Size):       {size:.4f} 份")
        print(f"预期净利润 (Profit):   {expected_profit:.4f} USDC")
        print("-" * 60)
        print("⚠️ 交易风险说明 (RISK EXPLANATION):")
        print("1. 延迟风险 (Latency Risk): 盘口价格变化极快，下单时价格可能已经发生不利变动。")
        print("2. 单腿失败风险 (Failed-Leg Risk): YES 或 NO 订单可能只有一方成交，导致暴露单边方向性头寸风险。")
        print("3. 网络及链上拥堵 (Polygon Congestion): 可能导致交易提交超时或签名失败。")
        print("=" * 60)

        # 3. 终端人工确认
        if self.config.manual_confirmation_required:
            try:
                phrase = self.config.confirmation_phrase
                confirm = input(f"若确认执行上述订单，请输入 {phrase} 并回车: ")
            except (KeyboardInterrupt, EOFError):
                print("\n输入中断，取消订单提交。")
                logger.info("终端输入被中断，取消交易。")
                return False

            if confirm.strip() != phrase:
                print("订单已取消。")
                logger.info(f"用户取消交易 (输入: '{confirm}')")
                return False

        # 4. 执行分支
        now_ms = int(time.time() * 1000)
        if self.config.dry_run:
            print("提示: DRY_RUN 已开启，本次订单未真实提交至 Polymarket 交易所。")
            logger.info("DRY_RUN 开启下模拟执行套利: %s, yes_price=%s, no_price=%s, size=%s",
                        market_info.get("market_id"), yes_price, no_price, size)
            
            # 保存到 live_trades 数据库作为 dry_run 记录
            trade_record = {
                "timestamp": now_ms,
                "market_id": market_info.get("market_id"),
                "yes_price": yes_price,
                "no_price": no_price,
                "size": size,
                "gross_edge": 1.0 - (yes_price + no_price),
                "net_edge": (1.0 - (yes_price + no_price)) - (expected_profit / size if size > 0 else 0),
                "estimated_fee": 0.0,
                "estimated_slippage": 0.0,
                "realized_pnl": expected_profit,
                "seconds_to_expiry": market_info.get("seconds_to_expiry", seconds_to_expiry or 0.0),
                "status": "dry_run_filled",
                "order_ids": '["mock_yes_hash", "mock_no_hash"]'
            }
            if self.storage:
                self.storage.save_live_trade(trade_record)
            
            # 发送订单成交通知告警
            self.alert_manager.send_order_alert(trade_record)
            return True
        else:
            # 实盘逻辑
            print("正在提交实盘订单...")
            logger.info("开始提交实盘套利订单: %s", market_info.get("market_id"))
            try:
                # 提交 YES 和 NO 订单
                yes_order_id = self._submit_clob_order(yes_token, yes_price, size, "buy")
                no_order_id = self._submit_clob_order(no_token, no_price, size, "buy")
                
                print(f"订单提交成功！\nYES 订单 ID: {yes_order_id}\nNO 订单 ID: {no_order_id}")
                
                trade_record = {
                    "timestamp": now_ms,
                    "market_id": market_info.get("market_id"),
                    "yes_price": yes_price,
                    "no_price": no_price,
                    "size": size,
                    "gross_edge": 1.0 - (yes_price + no_price),
                    "net_edge": (1.0 - (yes_price + no_price)) - (expected_profit / size if size > 0 else 0),
                    "estimated_fee": 0.0,
                    "estimated_slippage": 0.0,
                    "realized_pnl": expected_profit,
                    "seconds_to_expiry": market_info.get("seconds_to_expiry", seconds_to_expiry or 0.0),
                    "status": "submitted",
                    "order_ids": f'["{yes_order_id}", "{no_order_id}"]'
                }
                if self.storage:
                    self.storage.save_live_trade(trade_record)
                
                # 发送实盘订单提交成功告警
                self.alert_manager.send_order_alert(trade_record)
                return True
            except Exception as e:
                err_msg = f"实盘交易提交失败: {e}"
                logger.error(err_msg)
                print(f"❌ 交易提交出错: {e}")
                
                # 判定为单腿失败 (如果一方成功提交，但总的抛出异常)
                # 或者是彻底下单失败。这里作为 failed_leg 发送警报以保安全
                self.alert_manager.send_failed_leg_alert(market_info.get("market_id"), str(e))
                
                trade_record = {
                    "timestamp": now_ms,
                    "market_id": market_info.get("market_id"),
                    "yes_price": yes_price,
                    "no_price": no_price,
                    "size": size,
                    "gross_edge": 1.0 - (yes_price + no_price),
                    "net_edge": 0.0,
                    "estimated_fee": 0.0,
                    "estimated_slippage": 0.0,
                    "realized_pnl": 0.0,
                    "seconds_to_expiry": market_info.get("seconds_to_expiry", seconds_to_expiry or 0.0),
                    "status": "failed_leg",
                    "order_ids": "[]"
                }
                if self.storage:
                    self.storage.save_live_trade(trade_record)
                return False


    def _submit_clob_order(self, token_id: str, price: float, size: float, side: str) -> str:
        """
        对订单进行签名并提交至 Polymarket CLOB 交易所。
        """
        if self.config.dry_run:
            raise RuntimeError("安全警报：尝试在 DRY_RUN=True 下提交真实 CLOB 订单！")

        # 实盘模式下导入依赖
        from eth_account.messages import encode_typed_data
        import requests
        import time

        # 构建 Polymarket CTF Exchange 订单
        # 详见 Polymarket CLOB API 官方规范：https://docs.polymarket.com/
        
        # 转换数字精度 (USDC 为 6 位精度，Outcome Token 为 6 位精度)
        # 买入 Outcome Token：我们支付 USDC (makerAsset = USDC)，收到 Outcome Token (takerAsset = token_id)
        
        # 1. 整理参数
        usdc_address = "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174" # Polygon USDC
        maker_amount = int(size * price * 1e6)
        taker_amount = int(size * 1e6)
        
        # 2. 构建 EIP-712 结构
        # EIP-712 域名
        domain = {
            "name": "ClobExchange",
            "version": "1",
            "chainId": 137, # Polygon Mainnet
            "verifyingContract": "0x4b56E0C2D13063f6300a29d4759E396be829C1F8" # CTF Exchange 地址
        }
        
        # EIP-712 字段定义
        types = {
            "Order": [
                {"name": "salt", "type": "uint256"},
                {"name": "maker", "type": "address"},
                {"name": "signer", "type": "address"},
                {"name": "taker", "type": "address"},
                {"name": "makerAsset", "type": "address"},
                {"name": "takerAsset", "type": "address"},
                {"name": "makerAmount", "type": "uint256"},
                {"name": "takerAmount", "type": "uint256"},
                {"name": "expiry", "type": "uint256"},
                {"name": "nonce", "type": "uint256"},
                {"name": "feeRateBps", "type": "uint256"},
                {"name": "signatureType", "type": "uint8"}
            ]
        }
        
        salt = int(time.time() * 1000)
        expiry = int(time.time()) + 300 # 5分钟过期
        
        order_message = {
            "salt": salt,
            "maker": self.address,
            "signer": self.address,
            "taker": "0x0000000000000000000000000000000000000000",
            "makerAsset": usdc_address,
            "takerAsset": token_id,
            "makerAmount": maker_amount,
            "takerAmount": taker_amount,
            "expiry": expiry,
            "nonce": 0,
            "feeRateBps": 0,
            "signatureType": 1
        }
        
        # 3. 签名
        structured_data = {
            "types": types,
            "primaryType": "Order",
            "domain": domain,
            "message": order_message
        }
        
        signable_msg = encode_typed_data(full_message=structured_data)
        signed_msg = self.account.sign_message(signable_msg)
        signature = signed_msg.signature.hex()
        
        # 4. 提交到 Polymarket API
        headers = {
            "Content-Type": "application/json",
            "POLY-API-KEY": self.config.api_key,
            "POLY-SIGNATURE": "...", # 本处为简写签名头
            "POLY-TIMESTAMP": str(int(time.time())),
            "POLY-PASSPHRASE": self.config.api_passphrase
        }
        
        payload = {
            "order": {
                **order_message,
                "signature": signature
            },
            "owner": self.address
        }
        
        url = f"{self.config.api_url}/order"
        res = requests.post(url, json=payload, headers=headers, timeout=10)
        res.raise_for_status()
        
        return res.json().get("orderID", f"signed_order_{salt}")

