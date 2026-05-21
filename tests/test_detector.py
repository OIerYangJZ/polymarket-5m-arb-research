import json
import pytest
from src.opportunity_detector import OpportunityDetector
from src.orderbook import OrderBook

def test_opportunity_detector_no_opportunity():
    detector = OpportunityDetector(min_spread=0.01)
    
    # 模拟没有套利机会的情形 (价格总和等于 1.0)
    yes_book = OrderBook("YES_TOKEN")
    yes_book.bids = {0.49: 100}
    yes_book.asks = {0.50: 100}
    
    no_book = OrderBook("NO_TOKEN")
    no_book.bids = {0.49: 100}
    no_book.asks = {0.50: 100}
    
    # 手动重写获取买卖价的方法方便测试
    yes_book.get_best_bid_ask = lambda: (0.49, 0.50)
    no_book.get_best_bid_ask = lambda: (0.49, 0.50)
    
    opportunity = detector.check_arbitrage(yes_book, no_book)
    assert opportunity is None

def test_opportunity_detector_has_opportunity():
    detector = OpportunityDetector(min_spread=0.01)
    
    # 模拟存在套利机会的情形 (YES 卖价 0.45, NO 卖价 0.50, 总成本 0.95 < 0.99)
    yes_book = OrderBook("YES_TOKEN")
    no_book = OrderBook("NO_TOKEN")
    
    yes_book.get_best_bid_ask = lambda: (0.44, 0.45)
    no_book.get_best_bid_ask = lambda: (0.49, 0.50)
    
    opportunity = detector.check_arbitrage(yes_book, no_book)
    assert opportunity is not None
    assert opportunity["yes_price"] == 0.45
    assert opportunity["no_price"] == 0.50
    assert opportunity["expected_profit"] == pytest.approx(0.05)


def test_monitor_arbitrage_calculation():
    from src.monitor import check_arbitrage_opportunity
    
    # 模拟有套利空间: YES 0.45, NO 0.50, gross_sum = 0.95 < 1.0
    gross_sum, gross_edge, has_opp = check_arbitrage_opportunity(0.45, 0.50)
    assert gross_sum == 0.95
    assert gross_edge == pytest.approx(0.05)
    assert has_opp is True

    # 模拟没有套利空间: YES 0.52, NO 0.49, gross_sum = 1.01 >= 1.0
    gross_sum, gross_edge, has_opp = check_arbitrage_opportunity(0.52, 0.49)
    assert gross_sum == 1.01
    assert gross_edge == pytest.approx(-0.01)
    assert has_opp is False


def test_monitor_get_best_ask():
    from src.monitor import get_best_ask
    
    # 正常订单簿，有多个挂单价，需返回最低卖价
    book = {
        "asks": [
            {"price": "0.52", "size": "100"},
            {"price": "0.49", "size": "200"},
            {"price": "0.55", "size": "50"}
        ]
    }
    price, size = get_best_ask(book)
    assert price == 0.49
    assert size == 200.0

    # 空订单簿
    empty_book = {"asks": []}
    price, size = get_best_ask(empty_book)
    assert price is None
    assert size == 0.0


def test_monitor_stale_data_checks():
    import time
    from src.monitor import check_stale_data

    # 当前时间对应的正常时间戳 (延迟 1 秒)
    current_time_ms = str(int((time.time() - 1.0) * 1000))
    is_stale, lag = check_stale_data(current_time_ms, max_lag_seconds=5.0)
    assert is_stale is False
    assert lag == pytest.approx(1.0, abs=0.5)

    # 过去很久的时间戳 (延迟 10 秒 > 5 秒限制)
    stale_time_ms = str(int((time.time() - 10.0) * 1000))
    is_stale, lag = check_stale_data(stale_time_ms, max_lag_seconds=5.0)
    assert is_stale is True
    assert lag == pytest.approx(10.0, abs=0.5)


def test_monitor_handle_ws_message():
    from src.monitor import handle_ws_message, order_book_cache
    
    # 模拟初始 "book" 消息事件
    book_msg = json.dumps({
        "event_type": "book",
        "asset_id": "test_token_99",
        "bids": [{"price": "0.45", "size": "100.0"}],
        "asks": [{"price": "0.55", "size": "200.0"}],
        "timestamp": "1779258000000"
    })
    handle_ws_message(book_msg)
    
    assert "test_token_99" in order_book_cache
    cache_entry = order_book_cache["test_token_99"]
    assert cache_entry["bids"] == [{"price": "0.45", "size": "100.0"}]
    assert cache_entry["asks"] == [{"price": "0.55", "size": "200.0"}]
    
    # 模拟 "price_change" 事件 (新增 bid)
    pc_add_msg = json.dumps({
        "event_type": "price_change",
        "timestamp": "1779258001000",
        "price_changes": [{
            "asset_id": "test_token_99",
            "price": "0.46",
            "size": "150.0",
            "side": "BUY"
        }]
    })
    handle_ws_message(pc_add_msg)
    assert {"price": "0.46", "size": "150.0"} in cache_entry["bids"]
    
    # 模拟 "price_change" 事件 (删除 ask)
    pc_del_msg = json.dumps({
        "event_type": "price_change",
        "timestamp": "1779258002000",
        "price_changes": [{
            "asset_id": "test_token_99",
            "price": "0.55",
            "size": "0.0",
            "side": "SELL"
        }]
    })
    handle_ws_message(pc_del_msg)
    assert cache_entry["asks"] == []


