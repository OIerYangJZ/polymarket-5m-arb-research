# Polymarket 5分钟 BTC/ETH YES-NO 套利数据采集规范 (Polymarket 5-minute BTC/ETH YES-NO Arbitrage Data Collection Spec)

本规范定义了为进行 Polymarket 5分钟级别 BTC/ETH 预测市场套利研究所需要采集、维护和分析的完整数据字段，并阐述了数据深度、时间戳以及时效性检查（Stale-data Check）在量化研究中的核心作用。

---

## 1. 数据字段定义表 (Data Fields Definition Table)

| field_name | source_type | purpose | required | example_value |
| :--- | :--- | :--- | :---: | :--- |
| `market_id` | REST / WebSocket | 市场的唯一哈希标识符，用于 API 查询与数据归档 | 是 | `"0x098d63897b2bc6642d99d1460395a6b0c16b1dc9"` |
| `market_slug` | REST | 预测市场的友好 URL 缩写，用于人工排查和识别交易对 | 是 | `"btc-price-1415-up-down"` |
| `condition_id` | REST | 预测市场底层的 UMA 条件哈希标识，用于结算对账 | 是 | `"0x5f34793f2f814df5a9d8d66420395a6b0c16b1dc9952a"` |
| `yes_token_id` | REST | YES 代币的唯一 ERC1155 Token ID，下单时必需的标识符 | 是 | `"23456789012345678901234567890123456789012345678"` |
| `no_token_id` | REST | NO 代币的唯一 ERC1155 Token ID，下单时必需的标识符 | 是 | `"98765432109876543210987654321098765432109876543"` |
| `market_start_time` | REST | 5分钟市场开始计价的时间戳（Unix Epoch 秒） | 是 | `1789456123` |
| `market_close_time` | REST | 5分钟市场交易截止/到期时间戳（Unix Epoch 秒） | 是 | `1789456423` |
| `market_status` | REST / WebSocket | 市场状态标识：`active` (活跃), `closed` (关闭), `settled` (已结算) | 是 | `"active"` |
| `yes_best_bid` | WebSocket / REST | YES 合约的最佳买入价 (L1 档位价格) | 是 | `0.48` |
| `yes_best_ask` | WebSocket / REST | YES 合约的最佳卖出价 (L1 档位价格) | 是 | `0.49` |
| `yes_best_ask_size` | WebSocket / REST | YES 最优卖出价对应的挂单数量（深度） | 是 | `250.0` |
| `no_best_bid` | WebSocket / REST | NO 合约的最佳买入价 (L1 档位价格) | 是 | `0.50` |
| `no_best_ask` | WebSocket / REST | NO 合约的最佳卖出价 (L1 档位价格) | 是 | `0.51` |
| `no_best_ask_size` | WebSocket / REST | NO 最优卖出价对应的挂单数量（深度） | 是 | `150.0` |
| `bid_depth` | WebSocket / REST | 完整的买方订单簿数据（包含多档价格与数量的 L2/L3 数组） | 否 | `[[0.48, 100], [0.47, 500], [0.46, 1200]]` |
| `ask_depth` | WebSocket / REST | 完整的卖方订单簿数据（包含多档价格与数量的 L2/L3 数组） | 否 | `[[0.49, 250], [0.50, 1000], [0.51, 3000]]` |
| `last_trade_price` | WebSocket / REST | 该市场最近一笔发生的真实交易价格 | 否 | `0.49` |
| `timestamp` | 本地生成 | 本地系统接收并解析该条数据时的本地毫秒级时间戳 | 是 | `1789456200123` |
| `order_book_update_timestamp` | WebSocket / REST | Polymarket CLOB 服务器发出该订单簿更新时的交易所毫秒级时间戳 | 是 | `1789456200100` |
| `spread` | 本地计算 | 最佳卖出价与最佳买入价之差 (`best_ask - best_bid`) | 是 | `0.01` |
| `gross_sum` | 本地计算 | 双边最佳卖出价之和 (`yes_best_ask + no_best_ask`) | 是 | `0.97` |
| `gross_edge` | 本地计算 | 原始毛利润空间（未扣除摩擦）：`1.0 - gross_sum` | 是 | `0.03` |
| `estimated_fees` | 本地计算 | 预估单笔研究所占用的链上交互、Gas费及隐含手续费分摊 | 是 | `0.001` |
| `slippage_buffer` | 本地计算 | 为防止成交失败设置的滑点缓冲价格参数 | 是 | `0.005` |
| `net_edge` | 本地计算 | 扣除全部摩擦后的纯套利边际期望：`gross_edge - estimated_fees - slippage_buffer` | 是 | `0.024` |
| `max_fill_size` | 本地计算 | 在当前滑点及深度限制下，单笔研究所能撮合的最大代币合约数量 | 是 | `150.0` |

---

## 2. 核心架构原理与数据深度要求

### 2.1 为什么盘口（Top-of-Book / L1）数据是不足够的？

仅依靠 L1 数据（即 `yes_best_ask` 和 `no_best_ask`）进行套利研究，会在实际或高精度模拟中面临严重的**流动性错估风险**：
1. **深度极度匮乏**：在 5分钟高频交割市场中，盘口经常会出现仅挂有少量代币（例如只有几份，折合几美元）的“虚假盘口价格”。如果套利检测器仅以 L1 价格判断并触发下单，当试图交易 100 USDC 的头寸时，订单将立刻穿透 L1 档位，在 L2/L3 档以极差的价格撮合，导致实际买入成本显著 $> 1.0$ USDC，产生即时亏损。
2. **多档撮合计算（VWAP）**：真实套利必须以成交量加权平均价（VWAP）来计算成本。没有多档挂单深度，系统无法准确模拟大额订单的滑点表现。

### 2.2 为什么必须获取完整的订单簿深度（Depth）？

1. **计算 `max_fill_size`**：通过对 L2 深度进行由浅入深的累加，系统可以动态计算出在满足 $\text{成本} < 1.0$ 的约束下，最大能够安全吃掉的挂单总量，以此决定模拟仓位大小。
2. **识别滑点边界**：掌握深度可以让回测和模拟器重构当时的真实市场微观结构，使滑点模拟曲线更贴近真实物理网络环境下的撮合表现。

### 2.3 为什么时间戳（Timestamps）是不可或缺的？

1. **延迟测量（Latency Audit）**：通过比对本地接收时间戳（`timestamp`）与交易所撮合引擎时间戳（`order_book_update_timestamp`），能够精确度量当前网络状况、WebSocket 队列积压延迟及 API 往返时间（RTT）。
2. **时序校准（Time Synchronization）**：在对 YES 和 NO 两个独立代币的价格进行配对比较时，如果两者的更新时间戳相差过大（例如 YES 的数据是一百毫秒前的，NO 是刚更新的），直接配对计算会由于时序错位产生虚假的套利机会。

### 2.4 为什么时效性检查（Stale-Data Checks）是必不可少的？

1. **防范“幽灵套利机会”**：网络闪断或程序阻塞可能导致 WebSocket 数据停止推送，而内存中的订单簿状态停留在上一次更新的低价档位。如果不做时效性检查，系统会根据已过时的静态订单簿，持续检测到“极佳的套利机会”，若未来接入实盘将产生严重的发送无效单或亏损风险。
2. **前置保护熔断**：时效性检查为系统提供了直接的活性检测（Liveness Check）。如果 `timestamp - order_book_update_timestamp > 1000ms`，说明数据已经陈旧，系统应立即将相关市场的交易状态标记为 `STALE_REJECT`，强行阻断信号触发。
