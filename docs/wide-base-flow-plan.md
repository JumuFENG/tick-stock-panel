# 「宽基动向」扩展页设计方案

状态：**计划（未实现）** · 分支：`feat/wide-base-flow` · 上游仅作一次性历史导入：`national-team-etf-flow`

## 1. 目标与边界

在面板内新增自定义扩展页「宽基动向」，跟踪 34 只主要宽基 ETF 的**场内资金动向**，为「是否有大资金借道宽基 ETF 操作」提供可核查的观察信号。

**自动化边界**：

- **自动**：份额/净值每日定时更新 —— 盘后（15:10 后）尝试一次；盘前（08:30–09:10）检查前一交易日是否已更新，缺则补。状态落 `meta.json`，重启不会重复跑。
- **不自动**：当天场内估算（二期）。进入页面首次触发一次采集（估算只在交易时段尝试，二期），之后只有用户点「更新」才再跑一次。
- `GET /overview` 是纯读，永不触发取数。定时任务与页面刷新共用同一个 `POST /refresh` 服务函数。

四条口径红线（必须写进页面）：

1. 场内成交 ≠ 一级市场净申购，两层分开计算、分开展示，绝不相加。
2. ETF 份额变化 ≠ 国家队买卖；只输出「宽基异常流入·待核查」，**不出现「国家队买入 X 亿」**。
3. 未达放量门槛的正常成交视为正常波动，不给方向、不给金额。缩量日的大额净卖出因此不会被识别，页面须明示这一取舍。
4. 缺失/待更新保持 `null` 并标注，不填 0；份额未更新时不得把「份额未变」当「零流入」。

**不在范围**：定期报告解析、国家队持仓采集、日报/告警、回测、tick/Level2 主动买卖拆分（数据源无此能力）。

## 2. 分期交付

| 期 | 内容 | 验收 |
| --- | --- | --- |
| **一期（先行实现）** | 标的池、历史份额一次性导入、自维护份额/净值更新、ETF 日线回补、交易日历（本项目内）、5/20/60 窗口、B 层份额对照、页面骨架 + 手动更新 + 盘后/盘前定时任务 | 页面能给出 34 只的份额/净值/净申购与窗口；份额未更新显示「待更新」；`/overview` 不取数；盘后自动更新、盘前补漏 |
| **二期** | 当日场内估算（异常放量触发） | 本文 §6 口径；估算代码在一期只留**空实现** |

一期必须把二期要用的字段与状态位留好（`estimate` 段固定返回 `{"status":"not_implemented"}`），但**不写任何假数、不写半成品公式**。

## 3. 数据来源：只在上游拿一次历史

### 3.1 一次性导入（仅首次 setup）

`_etf_shares_cache.json`（945 KB，实测 2026-11-18 19:52 刷新）：

```text
shares      {YYYYMMDD: {code6: 份额(份)}}   1274 个交易日, 20210812 → 20261117, 34 只
trade_days  {days: [...]}                   8797 天, 1990-12-19 → 2026-12-31（含未来，仅用于导入时剔除幽灵日）
deep_start  "20210812"
```

- 只读打开，**导入一次**后写 `meta.json.bootstrapped_at`，此后任何请求都不再读上游目录（单测用 monkeypatch 断言）。
- `_kline_cache.json` 一期不用（那是分类指数日 K；二期若要画分类走势再接，不阻塞）。
- 目录来自 `WIDE_BASE_UPSTREAM_DIR`；未设置则读 `data/user_data/extensions/wide_base_flow/import/_etf_shares_cache.json`。两者都没有 → `status=uninitialized`，页面显示如何初始化，不报 500。

### 3.2 之后的更新：本项目自维护

**份额：东财 `push2` 的 `f84`（份），靠「值变了」判定新披露**

实测证据（2026-11-18 20:44）：

| 代码 | f84 当前值 | 上游缓存 20261117 | 上游缓存 20261116 |
| --- | --- | --- | --- |
| 510300 | 48,343,087,600 | 48,343,087,700 | 47,001,187,700 |
| 159919 | 14,200,416,768 | 14,200,416,676 | 13,838,616,676 |
| 560050 | 2,139,934,400 | 2,139,934,400 | 2,147,434,400 |

结论：**`f84` 是「最近一次已披露的日终份额」，不是「T 日份额」**。T 日收盘后它的值仍是 T−1；等基金公司披露后才跳到 T。`f86` 是行情快照时间戳（16:11），不是份额日期，不能用来给份额打日期。

所以更新规则只有一条：

```text
请求 34 只的 f84：任意时刻均可，唯一禁止窗口是交易日 09:15–09:30
   （此时「最近一个已收盘交易日」归属不明: 可能是 T, 也可能是尚未披露的 T−1）
若 value != 已存的最近一日份额  → 写入「最近一个已收盘交易日」的份额, source=f84
   （盘中 → 当日的前一交易日; 当日 15:10 之后 → 当日）
若 value == 已存值（整批都不变） → 不写、不报错, 页面显示「份额待更新」
```

> 盘中读到的一定是前一交易日的份额（T 日尚未收盘），所以盘中打开页面也能补上 T−1，不必等到晚上。

- 不用「全池同值」当异常：整批不变就是**未披露**，是常态（实测当日 19:52 上游最新仍为 T−1）。
- 两道防错护栏：①交易日探针返回未知 → 不写份额；②本地日线的最新日期比今天落后超过 1 个交易日 → 无法判定「最近已收盘交易日」，不写份额，标 `calendar_stale`（宁可 pending，也不把周二的份额记到周五）。
- 不做插值、不补中间日期。缺口 >1 个交易日时，只把最新值写到「最近已收盘交易日」并标 `share_gap`（页面显示「份额日期推算」）；缺口期间保持空缺，窗口按实际有效天数显示 `部分覆盖 (n/N)`。写入后缺口即闭合，下一天恢复正常精确判定。
- f84 请求失败/字段缺失 → 保留旧值，`share_pending`，不写成缺失以外的东西。

**净值：`api.fund.eastmoney.com/f10/lsjz`（`FSRQ`/`DWJZ`）**

- 有日期，无需推断。`httpx` + UA/Referer，串行 ≥1s，**按 `pageIndex` 翻页**（单页硬上限 20 条，`pageSize` 参数不生效），取最近 80 个交易日的净值（4 页/只），保证 60 日窗口有足够基期。
- 首次刷新 34 只 × 4 页 ≈ 136 次请求（约 1 分钟）；之后每天同样采样但只写入缺失日期（通常仅新增 1 条）。`nav_checked` 按天去重，同日不重复请求。

### 3.3 B 层计算（一期主体）

```text
share_change  = shares_t − shares_prev          # prev = 该只上一个有值的份额日
primary_flow  = share_change × nav_t            # 净值日期必须 == 份额日期, 否则 null + nav_pending
```

- 份额日期 < 最新交易日 → 整只 `share_pending`，`primary_flow = null`（不是 0）。
- 折算/合并守卫，与上游逐字一致：`rs = shares_t/shares_prev`、`rn = nav_t/nav_prev`，若 `|rs−1| > 0.30` 且 `(rs−1)(rn−1) < 0` 且 `0.6 < rs·rn < 1.6` → 判定折算，`primary_flow = 0`，标 `split_merge`（已知为零，非缺失）。
- 接受标准：20261117 及更早的 34 只份额/净值/净申购与上游页面逐只对得上。

### 3.4 定时任务（盘后 + 盘前补漏）

`startup(context)` 启一个 daemon 线程，约 60s 一拍，每拍只看当前北京时间。不依赖核心调度器（扩展启动早于核心 scheduler），也不新增核心钩子。

```text
盘后窗口  交易日 15:10–23:59     meta.schedule.post_close_day != 今天 → 跑一次 refresh("post_close")
盘前窗口  工作日 08:30–09:10     meta.schedule.pre_open_day  != 今天 → 检查上一交易日缺口, 缺则 refresh("pre_open")
其它时间  什么都不做 (不盘中轮询、不自动估算)
```

- **盘后跑一次**：只尝试一次，失败留 `last_refresh_result`，不循环重试；次日盘前会补。
- **盘前补漏**：比较 34 只的 `shares` / `nav` 最新日期与上一交易日；全部到位就只记状态、不发请求，缺任何一只才跑。
- 定时任务与手动「更新」走**同一个** `refresh()`：进程锁互斥、60s 去抖；页面刷新撞上定时任务时直接复用最近结果。
- 状态在 `meta.json.schedule`，进程重启后同一天不会重跑；跨日自然重置。
- 不做盘中估算：定时任务里没有二期 `compute()` 调用点（一期只有占位）。

## 4. 行情与交易日历：全部走本项目，不碰上游

### 4.1 标的池与分类

34 只、12 分类（沪深300×5、中证A500×8、中证1000×5、中证500×3、创业板×3、科创50×3、上证50×2、上证180×1、上证180金融×1、深证100×1、中证800×1、MSCI中国A50×1）。

上游把 `CAT_MAP` 写在 `refresh.py`，两个缓存里只有代码 → **分类映射随扩展维护**（`universe.py` 34 行数据）。单测：份额缓存最新日的每个代码必须命中映射，否则归「未分类」并告警，不静默丢弃。代码→带后缀 symbol 由 `instruments_etf`（1769 只，34 只全在）解析；缺失则跳过该只并记录，不猜 `.SH/.SZ`。

### 4.2 行情

| 用途 | 来源 | 说明 |
| --- | --- | --- |
| 日线（历史 + 定版） | `request.app.state.repo.get_etf_daily` | 本地仅 11 只，34 只中只有 510050/510300/510500 → 回补 31 只 |
| 回补 | `app/services/kline_sync.sync_daily_batch` + `repo.append_etf_daily` | 与 `/api/kline/sync` 同一条链路，24h 内不重复 |
| 实时快照（二期估算用） | `quote_service.get_quotes_compat()` | 零额外请求；缺快照的标的二期不估算，不为它新增加载 |

回补前不读 `date == 今天` 的行：`kline_etf_daily` 已含当日盘中快照（实测 `date=2026-11-18` 已在），半日 bar 不能进基线，也不能当定版。

`kline_etf_daily` 的 `volume` 存在 Int64/Float64 混型（实测扫描报 `SchemaError`），读取统一 cast 到 Float64。`amount` 单位元、`volume` 单位份（510300 20261118 `amount/volume` ≈ 4.05，可验证）。

### 4.3 交易日历（本项目内派生，不新增接口）

不引入上游 `trade_days`，也不新增外部日历源：

```text
trading_days(n) = 本地日线日期集合（池内 ETF ∪ 核心指数 000001.SH）最近 n 个交易日
今天是否交易日  = app/services/trading_day.is_trading_day()（已有探针；未知时按周末近似）
```

- 窗口只取集合内日期，非交易日天然被跳过。
- 本地日线为空 → 页面显示「本地无日线，请先同步」，不做猜测。
- 若日后证明派生日历不够用（例如需要未来交易日做预约），再在核心里加 `GET /api/calendar/trading-days` 并同步更新 `backend/tests/test_openapi_contract.py` 的冻结快照；一期不做。

## 5. 一期接口与页面

**接口**（`request.app.state.repo`，与核心 API 同一取数方式）

- `GET /api/custom/wide-base/overview`：纯读，毫秒级。返回 `as_of`、`session{state, is_trading_day}`、`upstream{state: uninitialized|ready, bootstrapped_at}`、`categories[]`、`etfs[]`、`windows{5,20,60}`、`quality{正常/待更新/缺失/折算}`、`estimate{status:"not_implemented"}`、`refresh_state{last_at, last_result}`。
- `POST /api/custom/wide-base/refresh`：唯一会取数的入口（页面手动、盘后定时、盘前补漏共用）。依次做：初始化导入（仅首次）→ 补拉缺失日线 → 更新份额/净值（份额在 09:15–09:30 外均可抓，净值随时可补）→ 重算最近 60 个交易日的派生行 → 写 `meta.json` 定时状态。进程锁 + 60s 去抖，返回新增/失败明细；失败保留旧数据。

**页面**（`frontend/src/custom/wide-base/`）

```text
extension.tsx   路由 /wide-base + 导航「宽基动向」（icon: TrendingUp）
Page.tsx        React.lazy
```
1. 头部：数据时刻、口径徽章、覆盖率、`最近份额日`、更新按钮、固定免责声明。
2. 进入页面：若当天没有触发过（`sessionStorage` 按日期打标）→ `POST /refresh` 再 `GET`；否则只 `GET`。**没有 `refetchInterval`、不挂 SSE 失效**。盘后/盘前由后台任务负责，不依赖页面打开；**估算只在交易时段尝试**（二期）。
3. 总览卡：34 只当日一级净申购合计、5/20/60 累计、有效/待更新只数。
4. 分类表：分类、当日 `Σ primary_flow`、有效只数、5/20/60、分类内涨跌幅中位数。
5. ETF 明细表：代码/名称/分类/最新收盘/涨跌幅/成交额/份额/份额变化/净值/份额净申购/质量标记；点代码 `openStockPreview`。
6. 当日估算占位卡：「第二阶段提供（异常放量触发）」，不显示任何数字。
7. 口径折叠区：公式、阈值、已知局限（份额披露滞后、缩量不关注、派生日历）。
8. 定时任务状态：「盘后已更新 / 待盘后更新」「盘前补漏已检查」，数据来自 `refresh_state`/`schedule`。

状态覆盖：加载、未初始化、空池、份额待更新、净值待更新、部分覆盖、接口错误、更新进行中/失败。数字统一「亿元」，`null` 显示「—」。

最新收盘/涨跌幅取本项目 ETF 日线（最近定版 bar），不发起实时行情请求；无日线时显示「—」。

**核心改动**（最小接线）：`frontend/src/lib/api.ts` 加 `WideBaseOverview` 类型 + `api.wideBaseOverview()` / `api.wideBaseRefresh()`（约 35 行）；`frontend/src/lib/queryKeys.ts` 加 `wideBaseOverview: ['wide-base-overview'] as const`。

## 6. 二期：当日估算口径（一期只留空实现）

唯一入口 `estimate.py::compute(rows, snapshot) -> dict`，一期直接 `return {"status": "not_implemented"}`；`service` 把它原样塞进 `overview.estimate`，页面渲染占位卡。**不写桩数据、不写半成品公式。**

二期公式（异常放量触发）：

```text
baseline    = 近 20 个交易日日均成交额 × elapsed_ratio     # 今天「正常应有」的成交额
surge_ratio = amount / baseline
excess      = amount − baseline                            # 异常放量部分(元)
vwap        = amount / volume
direction   = sign(价格 − vwap)
flow_est    = excess × direction   ，仅当 surge_ratio ≥ 1.5 且 excess ≥ 1 亿
            = null (quality="normal") 未达门槛 → 正常波动, 不给方向与金额
```

- 盘中 `amount`/`volume` 为 session-to-date，`elapsed_ratio = 已过连续竞价分钟 / 240`（9:30–11:30 + 13:00–15:00，15:00 封顶 1）；`elapsed_ratio < 0.25`（10:30 前）不给估算，标 `warmup`。
- 无分钟数据，`elapsed_ratio` 是均匀近似：A 股成交 U 型，早盘均匀基线偏低 → 早盘会**高估**放量（假阳性偏多），故 10:30 前不算，10:30–11:30 页面标「早盘偏松」。
- 盘后定版 bar 用同一公式（`价格=close`、`elapsed_ratio=1`），历史与当日可比。
- 基线不足 20 个有效交易日 → `no_baseline`；`volume<=0`/缺 `amount` → `degenerate`；价格恰等于 VWAP → `flat`。
- 阈值常量：`SURGE_MIN=1.5`、`MIN_EXCESS=1e8`、`BASELINE_DAYS=20`、`SESSION_MINUTES=240`、`WARMUP_MINUTES=60`、分类信号 `SIGNAL_MIN=3e8` 且同向放量 ≥2 只、单只信号 `SURGE_MIN=2.0` 且 `|flow_est|≥2e8`。

二期落地时只在 `POST /refresh` 里算一次（首次进页面或手动更新），不引入轮询；`GET` 返回进程内最近一次估算结果及其 `as_of`，进程重启后为空并提示「点更新」。

## 7. 存储（`data/user_data/extensions/wide_base_flow/`，单文件原子替换）

```text
shares.parquet  code, trade_date, shares, source(bootstrap|f84), observed_at, gap
nav.parquet     code, trade_date, nav_unit, source, fetched_at
daily.parquet   code, trade_date, open, high, low, close, volume, amount, change_pct,
                shares, nav, share_change, primary_flow, quality, updated_at
                # 唯一键 (code, trade_date)；派生表，可整段重算
meta.json       bootstrapped_at, bootstrap_source(路径/mtime/size), last_refresh_at,
                last_refresh_result, trading_days, codes,
                schedule{post_close_day, pre_open_day, last_trigger, last_error}
```

份额全量约 43k 行、净值约 3k 行、日线 34×60 行，体积可忽略。`daily` 只存定版行；盘中数据不落库。`trading_days` 是本项目派生日历的最近 120 个交易日，供 `GET` 纯读使用。

## 8. 实施步骤与验证

| 步骤 | 内容 | 验证 |
| --- | --- | --- |
| 1 | `universe.py` + symbol 解析 | 34 只/12 类；份额缓存最新日代码全覆盖；未知代码归「未分类」且不丢弃；`instruments_etf` 缺 symbol 时跳过并记录 |
| 2 | 首次导入 + `meta.json` | 样例 JSON → 行数正确；**第二次 refresh 不再读上游文件**（monkeypatch 断言）；坏 JSON 保留旧数据并报 `uninitialized`/错误，不清表 |
| 3 | f84 自维护 | mock：值变化 → 写入「最近已收盘交易日」且 `source=f84`；值不变 → 不写且 `share_pending`；09:15–09:30 不请求；探针未知/日历落后 >1 交易日 → 不写且标 `calendar_stale`；隔多日 → 只写最新日 + `share_gap`；请求失败 → 保留旧值 |
| 4 | 净值 + B 层 | `(Δshares × nav)` 精确值；净值日期不符 → `nav_pending` + null；份额最新 < T → `share_pending` + null；折算守卫 → 0 + `split_merge`；缺份额 → null |
| 5 | 交易日历派生 | 用 5 天样例日线：窗口只取并集日期；周末/节假日被跳过；本地为空 → `no_calendar`；不读取上游 `trade_days` |
| 6 | 窗口/聚合 | null 不参与求和也不当 0；5/20/60 精确天数；不足标 `部分覆盖 (n/N)` |
| 7 | `/overview` `/refresh` | 正常/未初始化/空库/并发 refresh（锁）/失败保留旧值；`GET` 不产生任何外采（mock 断言）；响应含 `as_of`/`quality`/`estimate.status` |
| 8 | 定时任务 | 盘后窗口当天只跑一次；盘前缺数据才跑、齐了只记状态；同一天重启不重复；非窗口不动作 |
| 9 | 前端 | `pnpm build`；进入页面只触发一次 POST（模拟二次挂载不重复）；无轮询；未初始化/待更新/部分覆盖/窄屏 |
| 10 | 与上游对账 | 20261117 及更早，逐只核对份额、净值、`primary_flow` 与上游页面一致 |

```bash
cd backend && uv run --frozen pytest tests/test_wide_base_flow.py -q
uv run --frozen ruff check app/custom/wide_base_flow tests/test_wide_base_flow.py
cd ../frontend && pnpm build
cd .. && git diff --check
```

## 9. 已知风险与待确认

1. **份额披露时点**：`f84` 收盘后仍是 T−1（实测），要等披露才跳。B 层当天大概率 `share_pending`，这是常态不是异常；页面必须写清楚，否则会被读成「没有净申购」。
2. **披露延迟跨日**：若 T 日份额到 T+1 早上才出现，仍归 T（写「最近一个已收盘交易日」）。若多日未打开页面导致跳过披露日，最新值只能写到「最近已收盘交易日」并标「日期推算」；中间日保持空缺，窗口按有效天数显示部分覆盖。
3. **f84 只有快照**：拿不到历史、拿不到份额日期，只能靠「值变了」定位；若某只 ETF 当日无变化（真实无申赎），也会显示「待更新」。这是可接受的保守误差。
4. **31/34 只无本地日线**：首次 refresh 需回补（受 `kline.daily` 限频，可能数十秒）；`repo._assert_daily_usable` 在日线待修补时抛 `DailyIntegrityError`，须捕获并降级为缺失，不整页失败。
5. **派生日历依赖本地日线**：长期不开页面、日线断更时窗口会短；页面用「部分覆盖」暴露，不补假日期。
6. **净值接口限频**：34 只串行 ≥1s，首次约 1 分钟；失败只影响对应 ETF 的 B 层。
7. **盘中不自动刷新**：份额/净值由盘后与盘前任务自动更新；盘中只在你点更新时刷新，页面数字会「停在那一刻」，必须显示 `as_of` 而不是假装实时。
8. **分类映射需人工跟进**：上游新增标的时本扩展标「未分类」，CI 单测会报出来；不静默丢。
9. **二期的成交压力代理**：`flow_est = 异常成交额 × ±1` 是上限不是净额，方向判定粗糙；必须与 B 层并列，永不写成「净申购」。
10. **旧口径已废弃**：`f84` 不在二期参与估算、`_kline_cache.json` 一期不导入、上游 `trade_days` 不再作为日历。

## 10. 与仓库的触点

只新增 `docs/wide-base-flow-plan.md`、`backend/app/custom/wide_base_flow/`、`backend/tests/test_wide_base_flow.py`、`frontend/src/custom/wide-base/`，并在 `frontend/src/lib/api.ts`、`frontend/src/lib/queryKeys.ts` 各加一段。核心数据流、`main.py`、`router.tsx`、OpenAPI 契约均不改；删掉这两个目录即可整体卸载。
