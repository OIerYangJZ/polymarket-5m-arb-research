# Polymarket 5分钟 BTC/ETH YES-NO 套利研究与模拟交易系统 (polymarket-5m-arb-research)

本项目专为 Polymarket 5分钟 BTC/ETH YES-NO 期权/预测市场套利研究及模拟交易（Paper Trading）而设计。

## ⚠️ 重要安全约束与免责声明

本系统处于纯研究与模拟阶段，设计并实施了以下安全红线约束：
1. **仅限研究用途**：本项目目前仅用于数据收集、套利机会检测与模拟交易研究。
2. **禁止实盘交易**：第一版本中未实现，且绝不调用任何真实的资金划拨或实盘下单接口。
3. **无私钥处理**：代码中不包含、不处理任何以太坊/Polygon 私钥或敏感 API 密钥。
4. **禁止下达真实订单**：系统不会向 Polymarket CLOB（限价订单簿）发送任何能够导致资产转移或交易成交的真实订单。
5. **默认模拟运行 (DRY_RUN)**：在所有交易及风险控制相关的模块中，`DRY_RUN` 必须默认为 `True`。任何实盘操作逻辑（若未来引入）必须在 `DRY_RUN=False` 且经过多重显式授权后方可执行。

---

## 项目结构

```text
polymarket-5m-arb-research/
├── README.md                 # 项目说明文档 (中文)
├── requirements.txt          # 项目依赖项
├── .env.example              # 环境变量配置模板
├── .gitignore                # Git 忽略文件配置
├── config.yaml               # 策略与运行参数配置文件
├── data/                     # 历史数据与回测数据存储目录
├── logs/                     # 系统运行日志目录
├── reports/                  # 回测及分析报告生成目录
├── src/                      # 核心源代码目录
│   ├── __init__.py
│   ├── config.py             # 配置加载与管理模块
│   ├── market_discovery.py   # 市场发现模块 (BTC/ETH 5分钟 YES-NO 市场)
│   ├── orderbook.py          # 订单簿数据订阅与解析模块
│   ├── opportunity_detector.py # 套利机会检测算法模块
│   ├── storage.py            # 数据持久化模块
│   ├── monitor.py            # 状态与性能监控模块
│   ├── paper_trader.py       # 模拟交易执行器
│   ├── report.py             # 报告生成模块
│   ├── live_trader.py        # 实盘交易占位模块 (非活性，仅占位)
│   ├── risk_manager.py       # 风险管理与限额检查模块
│   ├── reconciler.py         # 账目与持仓对账模块
│   └── alerts.py             # 告警与通知模块
└── tests/                    # 测试用例目录
    ├── test_detector.py      # 套利机会检测器测试
    ├── test_storage.py       # 存储模块测试
    ├── test_paper_trader.py  # 模拟交易器测试
    ├── test_risk_manager.py  # 风险管理模块测试
    └── test_dry_run.py       # Dry Run 安全机制测试
```

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

### 2. 配置环境

复制环境模板文件并进行配置：

```bash
cp .env.example .env
```

确保 `.env` 中的 `DRY_RUN` 设置为 `True`。

### 3. 运行测试

```bash
pytest
```
