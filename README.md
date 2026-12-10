# orderbook-engine

可嵌入的纯 Python 限价订单簿撮合引擎：价格-时间优先撮合、限价/市价/IOC/FOK、停损单、冰山单、只做 maker 的 post-only、自成交防护、改单、行情分析与确定性事件回放，零依赖（Python 3.11+ 标准库），面向回测、教学与策略仿真。

## 3 步上手

1. 挂单并撮合：

```python
from orderbook_engine import OrderBook

book = OrderBook()
book.limit_sell(quantity=10, price_cents=10000)   # 价格单位为整数分，10000 = 100.00
order = book.limit_buy(quantity=4, price_cents=10000)
print(order.status, book.trades)
```

2. 用 v2 订单类型做策略仿真：

```python
book.limit_sell(quantity=10, price_cents=10000, display_quantity=3)  # 冰山单，只显示 3
stop = book.stop_market_buy(quantity=2, stop_price_cents=10100)      # 停损单
book.limit_buy(quantity=5, price_cents=9900, post_only=True)         # 只做 maker
```

3. 看深度、算滑点、回放验证：

```python
from orderbook_engine import Side, estimate_slippage, check_invariants, replay_events

print(book.depth(levels=5))
print(estimate_slippage(book, Side.BUY, 5))
assert check_invariants(book) == []
assert replay_events(book.event_log).trades == book.trades
```

完整演示：`PYTHONPATH=src python3 examples/demo.py`

## 功能表

| 能力 | 说明 |
|---|---|
| 价格-时间优先撮合 | 最优价优先、同价 FIFO；成交价恒为 maker 价格；整数分价格与整数数量，无浮点误差 |
| 基础订单类型 | 限价单、市价单；GTC / IOC / FOK 三种有效期；FOK 先验可成交量，不足整单拒绝且订单簿不变 |
| 部分成交与撤单 | maker 与 taker 均可部分成交并跨档扫单；`cancel_order` 撤挂单或待触发停损单 |
| 账户归属 | 每单可带 `account_id`（str/int/None，任意可哈希值），供自成交防护识别同账户 |
| 停损单 | `STOP_MARKET` / `STOP_LIMIT`（仅 GTC）；以最近成交价为触发基准，触发后分别转为市价单 / 限价单；级联按买单停损价升序、卖单降序逐个触发 |
| 冰山单 | `display_quantity` 只显示一档切片；深度只计显示量；切片成交完后补片并回到同价队列尾部（失去时间优先） |
| Post-only | 会立即成交则整单拒绝且订单簿不变，不成交才挂单；仅限普通限价单 |
| 自成交防护 STP | `OrderBook(stp_mode=...)` 四种模式：`none` / `cancel_taker` / `cancel_maker` / `cancel_both`，同账户相遇时按模式撤单而非成交 |
| 改单 amend | 减量保优先；增量或改价失优先并回队尾，改价可立即成交；待触发停损单可改量/改停损价/改限价 |
| 行情分析 | VWAP（含滚动序列）、按成交笔数分桶的 OHLC、累计深度、订单簿失衡、滑点估计（不实际下单走簿）、成交统计 |
| 快照与回放 | `snapshot_state()` / `OrderBook.restore()` 全状态 JSON 快照；`event_log` + `replay_events()` 确定性重放出相同深度与成交 |
| 不变量检查 | `check_invariants(book)` 独立重算校验未交叉、FIFO、守恒、深度聚合、冰山显示状态等，返回违规列表 |
| 深度与最优价 | `depth()` 聚合深度（冰山只计显示量）、`best_bid` / `best_ask` / `spread_cents` / `mid_price_cents` / `last_trade_price` |

## 演示输出

```
=== quickstart: resting orders and a FIFO cross ===
Resting sells:
  Order(id=1, side=sell, type=limit, tif=GTC, price_cents=10000, qty=10, filled=0, status=open)
  Order(id=2, side=sell, type=limit, tif=GTC, price_cents=10000, qty=5, filled=0, status=open)
  Order(id=3, side=sell, type=limit, tif=GTC, price_cents=10100, qty=8, filled=0, status=open)

Buy 12 @ 10000:
  Order(id=4, side=buy, type=limit, tif=GTC, price_cents=10000, qty=12, filled=12, status=filled)
  s1: filled, s2: partially_filled (remaining=3)

IOC buy 12 @ 10100:
  Order(id=5, side=buy, type=limit, tif=IOC, price_cents=10100, qty=12, filled=11, status=cancelled)

FOK buy 5 @ 10100 (book empty):
  Order(id=6, side=buy, type=limit, tif=FOK, price_cents=10100, qty=5, filled=0, status=rejected)

Trades:
  Trade(id=1, price_cents=10000, qty=10, buy_order_id=4, sell_order_id=1, maker_order_id=1, taker_order_id=4)
  Trade(id=2, price_cents=10000, qty=2, buy_order_id=4, sell_order_id=2, maker_order_id=2, taker_order_id=4)
  Trade(id=3, price_cents=10000, qty=3, buy_order_id=5, sell_order_id=2, maker_order_id=2, taker_order_id=5)
  Trade(id=4, price_cents=10100, qty=8, buy_order_id=5, sell_order_id=3, maker_order_id=3, taker_order_id=5)

Depth snapshot (best first):
  BID DepthLevel(price_cents=9900, qty=10, orders=2)
  ASK DepthLevel(price_cents=10200, qty=4, orders=1)

Best bid: 9900, best ask: 10200, spread: 300 cents, mid: 10050.0

=== iceberg: display slice, refill loses priority ===
iceberg sell 10 (display 3): depth shows 8 visible of 15 total
buy 4 fills: order 1 x3, order 2 x1
iceberg filled=3 display_remaining=3 remaining=7; other filled=1
the refilled slice queued behind the other order, so unit 4 hit it

=== stop order: triggers on last trade price ===
stop-market buy 3 @ stop 10100: status=open, pending=1
after trades print 10100: stop status=filled, triggered=True, filled=3
last trade price: 10100

=== post-only rejection and self-trade prevention ===
post-only buy @ 10000 crossing best ask: status=rejected, trades=0
post-only buy @ 9900: status=open, best bid=9900
STP cancel_maker: self maker=cancelled, other maker=filled, taker=filled

=== amend: price change crosses, quantity decrease keeps priority ===
amend buy 10000 -> 10100: ok=True, status=filled
quantity decrease kept priority: first status=filled

=== analytics, invariants and replay ===
vwap: 10000.00 cents over 2 trades
ohlc bucket 1: open=10000 high=10000 low=10000 close=10000 volume=4
cumulative depth bids=[(9900, 6)] asks=[(10000, 7), (10100, 11)]
imbalance: -0.2941
slippage estimate buy 5: avg=10000.00 worst=10000 vs mid=50.00 cents (50.25 bps), filled=5
invariants: ok
replay equivalence: ok (5 events, 2 trades)
snapshot/restore equivalence: ok

demo done.
```

## 基准（本机实测 2026-12-10，种子化确定性数据）

| 场景 | 耗时 |
|---|---|
| 提交 20000 笔挂单限价单 | 0.881s |
| 10000 笔交叉单撮合（18019 笔成交） | 1.077s |
| 混合随机流 50000 事件（限价/市价/IOC/FOK/停损/冰山/撤单/改单） | 3.547s |
| 深度快照 ×1000（20000 单订单簿） | 0.262s |
| 事件回放 10000 事件 | 0.415s |
| 滑点估计 ×1000（20000 单订单簿） | 0.016s |
| 全状态快照 ×20（2000 事件订单簿） | 0.320s |

复跑：`PYTHONPATH=src python3 benchmarks/bench.py`

## 与同类工具的区别

GitHub `order-book` 主题实查（2026-12-10）：1,100 个仓库，头部 exchange-core/exchange-core 2,687 星——那是 Java 实现的生产级撮合核心，面向真实交易所的吞吐与持久化。本工具的切口完全不同：纯 Python、零依赖、可直接嵌入回测与教学代码的撮合引擎，把交易所级订单语义（停损、冰山、post-only、自成交防护、改单优先级）做成可单元测试、可确定性回放的纯逻辑，不做网络服务、不绑数据库。相比各类 C++/Java 生产撮合核心，本工具牺牲极致吞吐，换来三件事：一是确定性——订单号、成交号、序列号全来自计数器而非时钟，同一事件流永远得到同一结果；二是可验证——内置不变量检查器与事件回放，随机测试可逐事件校验守恒与 FIFO；三是可读性——核心模块可在一坐之间读完，适合把撮合规则本身当作教学与策略研究对象。价格用整数分而非浮点，避免十进制价格的二进制浮点误差。

## FAQ

问：停损单的触发基准是什么？
答：最近一笔成交价（`book.last_trade_price`）。停损买单在最近成交价大于等于停损价时触发，停损卖单在小于等于时触发；第一笔成交发生前没有基准价，任何停损单都不会触发。提交时若基准价已满足触发条件，停损单立即触发。

问：冰山单在深度里显示多少？
答：只显示当前切片的剩余量，隐藏部分不进深度；`order.remaining` 始终是总剩余量，`book.total_quantity_at()` 可查含隐藏的总量。切片成交完后补入下一片并回到同价队列尾部，排在已有订单之后。

问：自成交防护四种模式怎么选？
答：`none` 允许同账户自成交（默认）；`cancel_taker` 让主动单在碰到自有挂单时整单余量撤销且不挂单；`cancel_maker` 撤销自有挂单、主动单继续吃下一单；`cancel_both` 两边都撤。只有双方 `account_id` 非空且相同时才触发。

问：post-only 单为什么被拒绝？
答：post-only 保证只做 maker：若限价会与最优对手价交叉（买价大于等于最优卖价等），整单以 REJECTED 返回、订单簿不变、不产生任何成交；不交叉时正常挂单。市价单与停损单带 post-only 会在校验阶段被拒绝。

问：事件回放为什么能做到完全一致？
答：事件日志记录每一次提交（包括被拒绝的提交，因为它们也消耗订单号与序列号）以及每一次成功的撤单与改单；停损触发、STP 撤单等内部后果不单独记事件，重放原事件时自然复现。随机测试验证了重放后的深度、成交列表与订单状态与原簿逐项相等。

问：价格为什么用整数分？
答：浮点无法精确表示多数十进制价格，比较与成交价会失去确定性；整数分精确、排序快，且与真实交易所的离散价位网格一致。需要更细价位时整体缩放整数单位即可（例如以 0.0001 为单位），引擎不关心尺度。

## 测试

165 个 unittest 全部通过：v1 原有 34 个测试未改动继续通过；新增 131 个覆盖停损触发与级联、冰山补片优先级、post-only 拒绝、STP 四种模式与 FOK 交互、改单优先级、分析函数对独立蛮力参考实现的对照，以及种子化随机流逐事件不变量校验、独立参考撮合模型对照、回放与快照等价：

```
PYTHONPATH=src python3 -m unittest discover -s tests
```

## 方法口径

撮合：价格优先、同价按序列号 FIFO，成交价为 maker 价格；FOK 在成交前按可成交量预检，不足整单拒绝。停损：以最近成交价为触发基准，触发检查在每批成交后运行；级联逐个执行并在每次执行后重新评估顺序为买单停损价升序、卖单停损价降序、同价按序列号；触发后的停损单取新序列号（时间优先从触发时刻起算），停损市价单无流动性时余量撤销，停损限价单余量按 GTC 挂单。冰山：撮合只吃显示切片，切片耗尽后补 `min(display_quantity, remaining)` 并回队尾；同一笔主动单可在一轮撮合内吃掉多片冰山（补片后排在同价其他订单之后），FOK 可成交量按冰山总剩余量计。STP 与 FOK：`cancel_maker` 下 FOK 预检跳过自有挂单（它们会被撤销而非成交），`cancel_taker` 与 `cancel_both` 下预检计数在价格-时间序中首个自有挂单处停止。改单：减量保序列号与队位；增量或改价取新序列号回队尾，改价先以 taker 身份按新价撮合；post-only 单改到交叉价被拒绝且原单不变。滑点估计：只走可见量（冰山只计显示切片），基准价为双边都有时的中间价、否则最优对手价，滑点为正表示对 taker 更差（买单为均价减基准、卖单为基准减均价），bps 以基准价为分母。OHLC 按成交笔数分桶（成交记录无时间戳），最后一桶可不满。

## 项目结构

```
orderbook-engine/
├── src/orderbook_engine/
│   ├── __init__.py      # 公开导出
│   ├── models.py        # Order / Trade / DepthLevel 与枚举
│   ├── book.py          # OrderBook 撮合引擎、停损、STP、改单、回放
│   ├── analytics.py     # VWAP / OHLC / 深度 / 滑点等行情分析
│   ├── invariants.py    # 不变量检查器
│   └── validation.py    # 输入校验与 STP 模式定义
├── tests/               # 165 个 unittest
├── examples/demo.py     # 确定性完整演示
├── benchmarks/bench.py  # 种子化基准
├── ci/tests.yml         # CI（Python 3.11 / 3.12）
├── llms.txt
├── pyproject.toml
├── CHANGELOG.md
└── LICENSE
```

## License

MIT
