#!/bin/bash

# ==============================================================================
# Polymarket 5m Arbitrage Research & Paper Trading One-Click Execution Pipeline
# ==============================================================================

# 确保脚本发生任何错误时中断执行
set -e

# 设置输出颜色
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

echo -e "${BLUE}======================================================================${NC}"
echo -e "${BLUE}   Polymarket 5分钟 BTC/ETH YES-NO 套利研究与模拟交易一键运行脚本     ${NC}"
echo -e "${BLUE}======================================================================${NC}"

# 1. 明确显示当前的交易模式 (真实 vs 模拟)
echo -e "\n${YELLOW}[交易模式检测]${NC}"

# 读取 .env 文件中的 DRY_RUN 设置
DRY_RUN_VAL="True"
if [ -f .env ]; then
    # 匹配 DRY_RUN 键值，无视大小写和空格
    ENV_VAL=$(grep -i "^DRY_RUN=" .env | cut -d'=' -f2 | xargs | tr '[:upper:]' '[:lower:]')
    if [ "$ENV_VAL" = "false" ] || [ "$ENV_VAL" = "0" ] || [ "$ENV_VAL" = "no" ]; then
        DRY_RUN_VAL="False"
    fi
fi

if [ "$DRY_RUN_VAL" = "True" ]; then
    echo -e "当前模式: ${GREEN}【模拟交易 / 安全干跑模式】 (DRY_RUN=True)${NC}"
    echo -e "安全声明: ${GREEN}系统绝对不会向 Polymarket 交易所发送任何真实下单请求，不会产生真实资产扣减。${NC}"
else
    echo -e "当前模式: ${RED}【警告：实盘交易模式】 (DRY_RUN=False)${NC}"
    echo -e "安全警示: ${RED}系统将尝试加载以太坊私钥并向 CLOB 提交真实订单，请确保已经做好了充分测试！${NC}"
    
    # 强制进行倒计时二次确认，防止误操作
    echo -e "${YELLOW}由于检测到实盘模式，系统将在 5 秒后继续，按 Ctrl+C 可以随时退出...${NC}"
    sleep 5
fi

# 2. 检查并准备 Python 虚拟环境
echo -e "\n${YELLOW}[环境检查]${NC}"
if [ -d ".venv" ]; then
    echo -e "发现虚拟环境 .venv，正在使用虚拟环境..."
    PYTHON_BIN=".venv/bin/python"
    PYTEST_BIN=".venv/bin/pytest"
else
    echo -e "${YELLOW}未检测到 .venv 文件夹。尝试使用系统默认 python3 和 pytest...${NC}"
    PYTHON_BIN="python3"
    PYTEST_BIN="pytest"
fi

# 3. 运行自动化单元测试，确保风控与对账模块 100% 正确
echo -e "\n${YELLOW}[第一阶段: 单元测试校验]${NC}"
echo -e "正在执行 63 项系统安全及逻辑校验测试..."
PYTHONPATH=. $PYTEST_BIN
echo -e "${GREEN}✓ 所有安全测试通过！${NC}"

# 创建数据与日志文件夹以防不存在
mkdir -p data logs reports

# 4. 运行行情与机会监控
echo -e "\n${YELLOW}[第二阶段: 行情监控与机会收集]${NC}"
echo -e "启动 5m 涨跌期权行情监控程序，持续运行 1 分钟以收集快照并检测表面套利机会..."
PYTHONPATH=. $PYTHON_BIN -m src.monitor --duration-minutes 1 --assets BTC ETH

# 5. 生成套利机会研究报告
echo -e "\n${YELLOW}[第三阶段: 生成套利研究报告]${NC}"
echo -e "正在提取快照和表面机会数据并生成 opportunity_report.md..."
PYTHONPATH=. $PYTHON_BIN -m src.report --db data/polymarket.db --output reports/opportunity_report.md
echo -e "${GREEN}✓ 机会研究报告已生成: reports/opportunity_report.md${NC}"

# 6. 运行 Paper Trading 模拟交易引擎
echo -e "\n${YELLOW}[第四阶段: 运行模拟交易引擎]${NC}"
echo -e "启动 Paper Trader 进行带延迟重检与摩擦成本折算下的模拟套利，持续运行 1 分钟..."
PYTHONPATH=. $PYTHON_BIN -m src.paper_trade --duration-minutes 1 --latency-ms 500 --assets BTC ETH

# 7. 生成模拟交易 PnL 报告
echo -e "\n${YELLOW}[第五阶段: 生成模拟交易分析报告]${NC}"
echo -e "正在进行敏感性分析并生成 paper_trading_report.md..."
PYTHONPATH=. $PYTHON_BIN -m src.paper_trade_report --db data/polymarket.db --output reports/paper_trading_report.md
echo -e "${GREEN}✓ 模拟交易分析报告已生成: reports/paper_trading_report.md${NC}"

echo -e "\n${GREEN}======================================================================${NC}"
echo -e "${GREEN}   一键运行流水线执行完毕！所有的报告已成功保存在 reports/ 文件夹中。   ${NC}"
echo -e "${GREEN}======================================================================${NC}"
