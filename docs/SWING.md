# 波段流程（Jeff Sun）的日线量化实现

来源：Jeff Sun，[My Trading Tools, Process & Routine](https://jfsrev.substack.com/p/my-trading-tools-process-routine)，2026-12-23 读取。代码在 `swing.py`，测试在 `tests/test_swing.py`。

**研究用**：不上页面，不改变周度清单（`strategy.py` v2 规则）和纸面跟踪。

## 先说限制

1. **原文主要是一份链接目录。** 指标、筛选器、三档止损的具体做法大多写在链接到的 X 帖子和 TradingView 脚本里，这次没有读取（需要登录）。下表只把正文里直接写出的数字算作“原文”，其余标成“推断”（由原文能推出）或“猜测”（原文没有依据，只是选了一个数）。
2. **原文的方法以日内执行为核心**：开盘30分钟区间高点入场、入场时距日内低点不超过0.6ATR、按日内相对成交量确认。本仓库只有日线，这些只能近似，见“执行近似”。
3. **原文的品种和A股ETF差别很大**：原文做的是高ADR%的美股个股和杠杆ETF（“Quallamaggie will always choose the leveraged ETF … for its higher ADR%”）。A股ETF波动低、没有杠杆ETF，境内权益ETF还是T+1。紧止损（R≈0.6ATR）下1%风险需要的仓位常超过本金，必须截断，单笔实际风险和收益都会被压缩；往返0.2%成本按R计算也不小。报告第2节按回测数据算出这两个数。
4. 观察池是事后挑选的约70只ETF，日收益平均两两相关约0.45（README），独立样本远少于名单长度。消融表里的12个方案都在同一段样本上跑，从中挑最好的一行就是样本内选参数。

## 规则对照

| 原文 | `swing.py` 的实现 | 依据 |
|---|---|---|
| RVOL: “Relative volume compared to the average (typically 50-Day sessions)” | `rvol50` = 当日成交额 / 前50日平均成交额，只显示 | 50日：原文。不作入场条件：硬规则4对 “liquid ETFs” 豁免 RVOL（推断）；日内 RVOL 运行率日线算不出 |
| ADR% | `adr20` = 20日 (最高/最低 − 1) 的均值 | 原文未给公式，用 Swing Data 指标的通行定义（推断） |
| ATR% multiple from 50-MA | `ext50` = ((收盘 − SMA50)/SMA50) ÷ (ATR14/收盘)，ATR 用 Wilder 平滑 | 指标名：原文；公式按同名 TradingView 脚本的写法（推断，未逐行核对脚本） |
| 硬规则2：ATR% from 50-MA 超过4倍不入场 | 焦点名单要求 0 < `ext50` ≤ 4 | 4倍：原文；下限0（只做50日线上方的突破）：推断 |
| “Employing 6-7 x ATR% multiple from 50-MA for Indexes” | 大盘过滤：沪深300ETF `ext50` < 6 才开新仓 | 6倍：原文；用作开仓闸门：推断 |
| “My favorite indicator for partial profit taking into strength”；引用研究 “Trim at 7 ATR …” | `ext50` ≥ 7 时次日开盘卖出初始仓位的1/3（每笔只卖一次） | 7倍：原文所引研究的标题；1/3：猜测 |
| 硬规则1：入场时距日内低点超过60% ATR 不入场 | 成交价 − 开盘价 ≤ 0.6ATR（最坏路径下入场时的日内低点就是开盘价） | 0.6ATR：原文；日线近似：推断 |
| 硬规则5：开盘后30分钟再入场（ORH） | 未实现 | 日线无法实现 |
| 硬规则7：不逆着下降的200日线入场 | 排除“收盘 < SMA200 且 SMA200 低于20个交易日前”的ETF | 规则：原文；“逆着”“下降”的量化：推断 |
| 硬规则9：每个交易日新开仓不超过3笔 | `max_new = 3`，按 VARS 从高到低 | 3笔：原文；排序：推断 |
| 硬规则10/13：不追高，开盘跳空高开时谨慎 | 次日开盘已高于触发价则不买 | 推断 |
| 硬规则11：连续上涨天数越多越谨慎 | 只在报告里显示沪深300ETF连涨天数，不设阈值 | 原文没有数字 |
| 硬规则12：T+3 之后优先加仓已有持仓 | 未实现（不加仓） | 原文没有加仓条件 |
| 硬规则3、6、8、14、15、16（生物科技、数据/财报前、缺口阻力、反向ETF、未公开规则、价格线性） | 未实现 | ETF 没有财报跳空；宏观日历和缺口阻力区没有数据；规则15未公开；“线性”原文没有定义 |
| VCP：“I will NEVER enter a stock with prior loose price action” | 收敛代理：5日 ADR% / 20日 ADR% < 1 | 原则：原文；指标和阈值：猜测 |
| VARS（Volatility Adjusted Relative Strength） | `vars` = 近21日 Σ(当日涨跌/前一日ATR) − 沪深300ETF 的同一数值 | 原文只有名称，公式是猜测；21日对应原文的“1-month RS” |
| “Relative Strength First, Setup Second” | 焦点名单要求 `vars` > 0，并按 `vars` 排序 | 原则：原文；实现：推断 |
| 三档止损：“cap losses at -0.67R instead of -1R” | 仓位分三份，止损分别在 −⅓R、−⅔R、−1R | −0.67R：原文；三档位置由 (⅓+⅔+1)/3 = ⅔ 反推，和原文数字一致，但原文的具体档位在帖子里（推断） |
| T+3（T=执行日，+3=之后第3个交易日） | 第3个交易日收盘后，剩余止损上移到成本价 | T+3 定义：原文；保本止损：推断（原文 “already well above my breakeven stop level”） |
| “A 10-MA sell rule can sit you as long as 5 months” | T+3 之后收盘跌破10日均线，次日开盘全部卖出 | 10日线：原文；执行细节：推断 |
| 固定比例风险；“Limitation of 1% Risk To Equity” | 单笔风险1%净值，单只仓位上限25%，不加杠杆 | 1%：原文出现；25%上限：猜测 |
| 市场宽度（% of stocks above 20-MA, MMTW） | 报告显示境内权益ETF站上20日线的比例，不参与开仓判断 | 工具：原文；这里只有约50只ETF，不是全市场宽度 |
| “The most straightforward breadth indicator by Quallamaggie … simple MA principle” | 大盘过滤：沪深300ETF 收盘 > 20日线 | 原文没写是哪条均线：猜测 |
| 入场触发价 | 近20日最高价 + 0.1ATR 的止损买单 | 沿用本仓库 radar 的“突破参考”，不来自原文 |
| 流动性：杠杆ETF日均成交额超过1亿美元 | 沿用本仓库 2000万元/日 的门槛 | 原文数字不适用于A股ETF |

## 执行近似

- 收盘后出焦点名单，第二个交易日执行，和周度清单“收盘出信号、次日成交”一致。
- 次日最高价达到触发价才成交，成交价取触发价；开盘已高于触发价视为跳空，不追（消融方案“高开也追”改为按开盘价成交）。
- 日线不知道当天先到高点还是先到低点。模拟一律取**最坏路径**：先成交，之后才出现当日最低价。因此入场时的日内低点等于开盘价，止损价落在当日区间内就算触发。
- 初始风险 R = 0.6ATR，即原文允许的最大日内低点距离。原文的止损放在日内低点，实际 R 通常更小；这里取上限，止损更宽、仓位更小。
- 境内权益ETF T+1：买入当天不能卖，止损最早在次日执行，次日跳空低开就按开盘价卖出，亏损可能超过 −1R。跨境、商品、债券、可转债ETF按 T+0 处理（`same_day_sellable`）。消融方案“不受T+1限制（假设）”取消这个约束，只用来量化T+1的影响；在最坏路径假设下，取消T+1会让当天就被打止损的交易变多。
- 成本单边0.1%（与周度清单相同），闲置资金按年化1.5%计息。

## 运行

```sh
python backtest.py --fetch     # 先拉5年日线，写入 data_cache/backtest_klines.json
python swing.py                # 读同一份缓存，写 reports/swing.md 和 reports/swing.json
python swing.py --cache data_cache/hithink_klines.json   # 用生产缓存只看最新焦点名单
python swing.py --synthetic    # 合成数据，只检查流程
```

Actions 手动运行 **Momentum backtest** 时会顺带运行 `swing.py`，结果在运行摘要和 artifact 里。报告包括：

1. 基准方案和11个消融方案的年化、回撤、夏普、平均仓位、笔数、胜率、平均R、盈亏比；
2. 基准方案的交易统计：平均盈利/亏损R、三档止损全部触发的比例、持有天数、卖出原因分布、分年度收益、R 占价格的比例、截断后的实际单笔风险、按R计的成本；
3. 最新收盘的大盘情境（沪深300ETF的 ATR% 倍数、20日线、连涨天数、ETF宽度）和次日焦点名单（触发价、三档止损价、仓位）。

真实数据的回测结果以运行生成的 `reports/swing.md` 为准，本文件不引用任何回测数字。
