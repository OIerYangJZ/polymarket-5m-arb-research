# Polymarket 5分钟 BTC/ETH YES-NO 微套利研究策略说明书 (Polymarket 5-minute BTC/ETH YES-NO micro arbitrage research)

本策略说明书详细阐述了针对 Polymarket 5分钟级别 BTC 和 ETH 涨跌（YES-NO）预测市场微套利的研究框架、交易逻辑、风险控制以及模拟验证标准。

---

## 1. 策略目标 (Strategy Objective)

在 Polymarket 的 BTC/ETH 5分钟涨跌预测市场中，实时检测、验证并模拟执行一种双边套利机会：
**当在同一个5分钟预测市场中，同时购买 YES 合约和 NO 合约的最优卖价（Best Ask）之和，加上预估交易摩擦（手续费与滑点缓冲）后，总成本低于 1.00 USDC 时，即存在理论上的无风险/低风险套利空间。** 

由于 YES 和 NO 是互斥且穷尽的两个事件，在期权/预测市场到期交割时，必然有且仅有一个事件发生（YES 归为 1.0 USDC，NO 归为 0.0 USDC；或反之）。因此，如果建仓总成本 $< 1.0$ USDC，在持有至到期交割时，将获得确定的 1.0 USDC，套利利润为：
$$\text{利润} = 1.0 - (\text{YES 价格} + \text{NO 价格} + \text{交易摩擦})$$

本研究旨在评估此类机会的出现频次、持续时间、深度以及在扣除延迟和滑点后的实际可执行性。

---

## 2. 市场范围 (Market Scope)

本策略聚焦于高频、短周期的 Polymarket 预测市场：
- **BTC 5分钟涨跌市场 (5-minute BTC Up/Down markets)**：以 5分钟为一周期，预测 BTC 价格在周期结束时是上涨还是下跌。
- **ETH 5分钟涨跌市场 (5-minute ETH Up/Down markets)**：以 5分钟为一周期，预测 ETH 价格在周期结束时是上涨还是下跌。

这两类市场由于到期时间极短（5分钟），价格波动剧烈，且双边订单簿由不同的流动性提供商（LP）及算法自动维护，在市场剧烈波动时容易出现短暂的价格失衡。

---

## 3. 入场条件 (Entry Condition)

系统仅在满足以下数学不等式时触发模拟买入信号：

$$\text{YES\_Best\_Ask} + \text{NO\_Best\_Ask} + \text{Estimated\_Fees} + \text{Slippage\_Buffer} < 1.00 \text{ USDC}$$

其中：
- **YES_Best_Ask**：当前 YES 代币订单簿上的最低卖出要价（最优惠卖出价）。
- **NO_Best_Ask**：当前 NO 代币订单簿上的最低卖出要价（最优惠卖出价）。
- **Estimated_Fees**：预估的交易手续费。Polymarket CLOB 目前暂无直接的手续费，但需计入潜在的操作摩擦、Gas 成本或未来的交易征税。
- **Slippage_Buffer**：滑点缓冲。由于市场行情瞬息万变，需预留安全边际（例如 0.005 - 0.01 USDC），以防止实际撮合价格劣于检测到的最优价。
- 净套利空间（Net Edge）须大于策略设定的最小阈值（例如 $0.005 \text{ USDC} / \text{双边合约}$）。

---

## 4. 禁忌交易条件 (No-Trade Conditions)

为了防范市场异常、数据滞后和操作风险，当发生以下任意一种情况时，**系统必须强行停止或拒绝触发交易**：

1. **临近到期 (Market is near expiry)**：
   - 距离 5分钟市场到期结算时间小于设定的阈值（例如小于 15 秒）。在此阶段，订单簿流动性可能瞬间枯竭，且可能无法完成双边订单的撮合。
2. **买卖深度不足 (Insufficient Ask Depth)**：
   - 订单簿最优卖价上的挂单数量（Size）低于设定的最小起投量。例如，若我们计划模拟买入 10 份合约，而 YES 或 NO 的最佳卖单档位深度不足 10 份，则不予触发，防止因滑点吃穿深度导致实际成本超标。
3. **数据陈旧 (Order book data is stale)**：
   - 订单簿数据最后更新时间戳与当前系统时间差超过设定的心跳上限（例如超过 1.0 秒），表明当前订单簿未同步，拒绝使用旧数据决策。
4. **网络连接断开 (WebSocket is disconnected)**：
   - WebSocket 实时流或网络心跳异常，通信链路处于重连或不稳定状态。
5. **代币 ID 无法验证 (Token IDs cannot be verified)**：
   - YES 或 NO 合约的 ERC1155 Token ID 无法从 Polymarket 官方 API 获取、或与市场映射表校验失败。
6. **净空间低于阈值 (Net edge is below threshold)**：
   - 扣除所有费用和滑点缓冲后，计算得出的预期利润率低于设定的最小阈值（Min Net Edge）。
7. **触及风控限额 (Daily loss limit or failed-leg limit is reached)**：
   - 模拟账户本日累计亏损（如由单边成交失败引起）达到日最大亏损限额；或单边成交失败次数（Failed-Leg Count）达到最大允许上限。

---

## 5. 所需数据字段 (Required Data Fields)

系统在运行、分析和存储中必须采集和维护以下数据结构：

| 数据类别 | 字段名称 | 类型 | 说明 |
| :--- | :--- | :--- | :--- |
| **市场元数据** | `market_id` | String | 预测市场的唯一标识符 (Polymarket Market Active ID) |
| | `market_name` | String | 市场名称，如 "BTC Price at 14:15 Up/Down" |
| | `expiration_timestamp` | Integer | 市场到期时间戳（Unix Epoch 秒） |
| | `yes_token_id` | String | YES 代币的唯一代币 ID (ERC1155 Token ID) |
| | `no_token_id` | String | NO 代币的唯一代币 ID (ERC1155 Token ID) |
| **实时行情数据** | `timestamp` | Integer | 接收到行情时的系统毫秒级时间戳 |
| | `yes_best_ask` | Float | YES 合约最优卖价 |
| | `yes_best_ask_size` | Float | YES 最优卖价挂单深度数量 |
| | `no_best_ask` | Float | NO 合约最优卖价 |
| | `no_best_ask_size` | Float | NO 最优卖价挂单深度数量 |
| **套利机会记录** | `opportunity_id` | String | 机会的唯一 UUID |
| | `raw_sum` | Float | 未处理摩擦前的原始价格和 (`yes_best_ask + no_best_ask`) |
| | `net_edge` | Float | 扣除预估摩擦后的纯利润期望 |
| **模拟交易记录** | `trade_id` | String | 模拟成交单唯一标识符 |
| | `leg_status` | String | 模拟双边成交状态（`BOTH_FILLED`, `YES_FAILED`, `NO_FAILED`, `REJECTED`） |
| | `fill_slippage` | Float | 模拟执行时的实际滑点偏差值 |

---

## 6. 模拟交易规则 (Paper Trading Simulation Rules)

本策略实施纯模拟交易（Paper Trading），遵循以下严格的仿真回测机制：
1. **真实延迟模拟 (Execution Latency Simulation)**：
   - 订单发出和确认必须模拟加入网络延迟（例如 100ms - 300ms）。在延迟结束后，使用当时最新的订单簿价格来决定是否撮合，而非下单瞬时的历史价格。
2. **深度撮合限制 (Liquidity-based Matching)**：
   - 模拟成交量不能大于订单簿挂单量的一定比例（例如最高使用 Best Ask 挂单深度的 50%）。如果下单量超过该深度，超额部分必须以更差的二档或三档价格进行结算（即滑点计算）。
3. **单边撮合失败 (Failed Leg / Legging Risk Simulation)**：
   - 在高频套利中，存在购买 YES 成功但购买 NO 失败的风险（"Legging Out"）。模拟系统应设定一定的单边撮合失败概率（例如根据历史波动率和延迟，设定 2% 的概率导致第二边无法以期望价格成交），从而测试策略在单边暴露下的风险表现。
4. **虚拟账户对账 (Virtual Ledger Reconciliation)**：
   - 模拟充值初始资本（如 1,000 USDC），每笔模拟订单必须更新虚拟资金池，并在周期结束市场交割时，自动进行头寸归零和利润结算。

---

## 7. 实盘交易风险 (Live Trading Risks)

虽然本项目**严格禁止实盘下单**，但在策略研究设计中必须预判实盘可能面临的重大风险：
- **单边成交风险 (Legging Risk)**：由于套利涉及两个独立代币的购买，API 响应延迟或订单簿剧烈变化可能导致 YES 成交而 NO 撤单/失败，导致策略从“无风险套利”演变成“单边裸多/裸空”。
- **极端滑点 (Extreme Slippage)**：在市场快速波动的 5分钟到期前夕，流动性提供者可能会瞬间撤单，导致吃单成本远超预期，套利空间瞬间变为负值。
- **交割与结算延迟 (Settlement Delay)**：Polymarket 依赖外部预言机（UMA）进行结算验证，虽然 5分钟市场理论上即时结算，但预言机争议或交割滞后可能导致资金占用时间延长，降低资金利用率。
- **系统性网络故障 (API/Network Disconnection)**：Polymarket CLOB 接口的 WebSocket 连接在高峰期可能产生断流、消息挤压或连接重置，使得数据产生数秒级延迟。

---

## 8. 日志记录字段 (Logging Fields)

所有策略行为必须按照以下结构化日志输出，以便追溯：
- `[TIMESTAMP]`: 毫秒级日志发生时间。
- `[STRATEGY_STATUS]`: 策略当前状态（如 `DISCOVERING`, `MONITORING`, `DETECTED`, `SIMULATING_ORDER`, `RECONCILING`）。
- `[OPPORTUNITY_DETAIL]`: 记录发现套利机会时的详细数据，格式如 `Market: {market_id} | YES: {yes_price} | NO: {no_price} | Edge: {net_edge}`。
- `[ORDER_STATUS]`: 模拟订单成交日志，记录买入腿、卖出腿的成交价及模拟单边滑点。
- `[SAFETY_CHECK]`: 风控检查日志，记录对 `dry_run`、到期时间、账户上限以及网络心跳的持续自检。

---

## 9. 成功指标 (Success Metrics)

策略研究的评估标准由以下指标定义：
- **机会频次与分布 (Opportunity Frequency)**：每天/每小时检测到符合条件的套利机会数量，以及在 BTC 与 ETH 市场之间的分布差异。
- **机会存活寿命 (Opportunity Lifespan)**：套利机会从产生到最优价被他人吃掉或撤销的平均持续时间（单位：毫秒）。
- **模拟夏普比率与盈亏比 (Simulated Sharpe & Profit Factor)**：模拟交易中，扣除摩擦与单边失败损失后的综合表现。
- **单边成交失败率 (Legging Rate)**：模拟延迟交易中，未能实现双边同步完全成交的比例。
- **无风险毛利 (Simulated Net Profit)**：虚拟本金在一段时期内，扣除假设的所有滑点和单边失败割肉损失后的绝对净收益。

---

## 10. 紧急熔断机制 (Kill-Switch Conditions)

模拟环境与未来潜在实盘环境中均需配置自动触发的熔断开关（Kill-Switch），一旦触发必须立刻终止所有交易行为并清除本地挂单：
1. **单日亏损熔断 (Daily Loss Limit)**：当模拟账户单日累计净值亏损达到上限（例如模拟账户的 2% 或 $20 USDC）时，自动触发熔断。
2. **连续单边失败熔断 (Consecutive Failed-Leg Limit)**：如果连续出现 3 次买入 YES 成功但买入 NO 失败（或反之）的单边失衡，强行熔断并报警，提示可能有系统性 API 延迟或订单簿不同步。
3. **心跳超时熔断 (Heartbeat Timeout Limit)**：如果 WebSocket 行情推送或 API 连接中断超过 5 秒，系统自动执行紧急熔断状态。
4. **手动急停指令 (Manual Emergency Override)**：监控模块监测到操作员触发的手动急停信号（如本地生成 `KILL_SWITCH` 信号文件），系统必须在 50 毫秒内终止。

---

> **警告：**
> 本策略说明书仅用于定量学术研究与模拟沙盒（Paper Trading）测试。项目第一版坚决禁止任何真实的实盘交易代码编写与私钥配置。
