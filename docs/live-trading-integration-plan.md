# 实盘交易对接方案（pyphon 5888）

> 状态：P1 已实现（只读镜像 + 实盘页 + 自选同步，未提交）；P2 下单、P3 自动触发未实现。
> 范围是面板与 pyphon 的读镜像、人工下单，以及和「自选 /
> 模拟盘 / 持仓提醒」的边界。数据口径、扩展位与测试要求遵循
> [CONTRIBUTING.md](../CONTRIBUTING.md) 与 [secondary-development.md](secondary-development.md)。

## 1. 结论摘要

- pyphon 现状**可以做只读镜像，不足以做可靠下单网关**：`/trade` 无回执、
  无委托查询、无撤单，且持仓/成本是登录时快照。P0 先补回执/委托/持仓刷新；
  **pyphon 认证 V1 不做**，按同机受信网络假设，等需要时再加（§5.3）。
- 三个既有功能与实盘的边界：
  - **自选**：V1 唯一新增交互。只加「同步实盘标的」，复用现有自选/分组，不新建清单。
  - **模拟盘**：**不同步、不共账本、不转单**。只借鉴它的订单生命周期与事件触发语义（§9.2）。
  - **持仓提醒**：当前无需求，**不做导入**。它的「批次 → 派生监控规则 → 告警事件」链路
    可作为未来实盘信号触发方式的参考（§9.3）。
- `/start` 是**非交易时段用户手动登录券商**的入口，不是自动化交易入口。交易时段由 pyphon
  自身定时任务登录，面板不代理 `/start`、也不依赖它启动交易。
- **不调用 pyphon 的 `/config`**（这是 pyphon 设置页专用的路由，且会返回账号/密码等敏感字段）。
  面板需要的基本信息从 `/status` 推导，佣金/税率在 TSP 设置页配置（§5.4）。
- **V1 不给 pyphon 加认证**（不加 Token、不改 CORS/绑定）。面板会话认证只保护 `/api/*`；
  pyphon 按“同机、受信网络、不暴露 5888”的假设运行，等需要时再补认证。
- `count < 10` 在 pyphon 里表示**仓位比例**（1=全部、2=1/2、3=1/3……），不是手数。
  面板正常路径始终发送绝对股数（整百、≥100）；比例只作为可选快捷输入，最终数量以回执为准。
- 实盘账户：`normal` 为普通账户；`collat + credit` 为信用账户的两个子账户
  （持仓/资产/成交在 `collat`，融资买入走 `credit`，见 §4）；`track_*` 是虚拟演练账户。
- **不做轮询**：页面打开/手动刷新时取一次快照，买卖前再查一次；盘中用「初始快照 +
  当日成交 + 已报委托」在面板侧推算展示，不后台定时查券商（§7）。

## 2. 现状盘点

### 2.1 面板侧

| 功能 | 代码位置 | 现有语义 | 与实盘的关系 |
| --- | --- | --- | --- |
| 自选 | `backend/app/services/watchlist.py`、`api/watchlist.py`、`frontend/src/pages/Watchlist.tsx` | 标的清单 + 多值分组，无持仓、无资金 | **V1 同步实盘持仓标的**；不反向写 pyphon |
| 持仓提醒 | `backend/app/strategy/lots.py`、`api/lots.py`、`frontend/src/custom/lots/` | 手工登记买入批次，派生出止盈止损/到期监控规则 | 无需求，不导入；派生规则模式仅作参考 |
| 模拟盘 | `backend/app/strategy/paper.py`、`paper_auto.py`、`paper_watch.py`、`api/paper.py`、`frontend/src/custom/paper/` | 虚拟资金 + 真实行情撮合；订单/成交/净值由本地台账重放 | 不共账本；借鉴订单状态机、事件触发与仓位约束 |

可复用的既有机制：

- 告警唯一出海口：`quote_service._evaluate_monitors` → `alert_store.append_many` + `bus.publish("alert")`
  → SSE / 语音 / 系统通知 / Webhook。实盘事件沿用这条管道，不新增推送设施。
- 成交事件形状（`paper._fill_event`）：`{source, type, severity, ts, symbol, side, qty, price, account_id, message}`。
  实盘用 `source="live"`，前端 `AlertToast.tsx` 与 `lib/voiceBroadcast.ts` 各加一处映射即可。
- 扩展加载：后端 `backend/app/custom/<pkg>/__init__.py`（`EXTENSION_ID` + `setup(registrar)`），
  前端 `frontend/src/custom/<ns>/extension.tsx`。实盘全部走 L2 扩展，不改核心自选/模拟盘/提醒代码。
- 安全边界：`auth_middleware` 默认保护 `/api/*`；`api_gateway.required_scope` 是 API Token
  白名单，`/api/custom/*` 不在表内 → 只允许浏览器会话，不对外开放 Token。

### 2.2 pyphon 侧（`/Users/chuazhou/dev/pyphon`，默认 5888）

| 接口 | 实际行为 | 对接注意 |
| --- | --- | --- |
| `GET /status` | `{running, status, accounts[]}` | `accounts` 含 `normal / collat / credit / track_*` |
| `GET /start` | 手动触发券商登录；`handleStart` 先置 `running=True` 再校验 | **人工入口**，非自动化；面板不调用 |
| `GET /assets?account=` | `{pure_assets, available_money}`，来自内存快照 | 未登录/未启动返回 `error` 字段而非 4xx |
| `GET /stocks?account=` | 持仓 + 自选股，字段 `code/name/holdCount/availableCount/holdCost/latestPrice`；买入批次在 `strategies.buydetail` | 持仓只在登录时 `load_assets()` 刷新，盘中不更新（§2.3） |
| `GET /deals?account=` | 当日已完成/已撤/废单，按 code 分组 | 每次现查券商；`部成` 15:00 前不返回；`credit` 恒空；无手续费字段 |
| `POST /trade` | `{code(6位), tradeType:B/S, account, price, count, strategies}` | 成功/失败都返回 `{"status":"success"}`，不返回委托编号与实际数量 |
| `GET /config`、`POST /config` | pyphon 设置页专用，读写 `config.json` | **面板不调用**；会返回账户号、加密密码与数据服务 Authorization 头 |
| `GET /rzrq`、`GET /istradingdate` | 融资融券资格、交易日探针 | 面板已有交易日历，不依赖 |

### 2.3 必须先正视的契约缺口

1. **无认证**：`uvicorn.run(host="0.0.0.0")` + `allow_origins=["*"]`，任意能访问 5888 的进程或
   网页都可下单。**V1 明确不补**（用户决定），按同机/受信网络部署；`/config` 继续留给
   pyphon 设置页，面板不读写。若以后把 5888 暴露到局域网/公网，再补 Token/CORS/绑定。
2. **无下单回执**：`Accld.buy_stock/sell_stock` 内部失败只写日志，`Account.trade` 无返回值，
   `handleTrade` 恒返回成功。面板无法区分「已报」「被拒」「结果未知」。
3. **无委托查询/撤单**：`get_orders()` 已能解析 `已报/部成/已成/废单`，但没有对外端点。
4. **持仓是登录时快照**：`load_assets()` 只在登录调用一次，盘中 `check_orders` 只追加
   `buydetail`，`holdCount/holdCost/latestPrice` 直到收盘 `load_deals → archive_deals` 才更新。
   **不能用它算盘中持仓与盈亏。**
5. **数量语义**：`Account.trade` 中 `count < 10` 会走比例分支：
   `final_count = 100 * (acount // 100 / count)`；`count == 0` 则按该股绑定的策略金额自动算量。
   - 1=全部、2=1/2、3=1/3……；比例分支使用浮点除法，可能出现非整百数量
     （例如可用 2900 股、`count=2` → 1450 股），并且 `final_count < 100` 只记日志、静默丢弃。
   - 面板正常路径必须发送 **≥100 的整百股**（`count >= 10` 才不会进入比例分支），永不发送 `0`。
6. **账户路由**：`buy_stock(account="credit")` 会先刷新担保品资产；若 `collat.available_money`
   足够，会**静默改走 `collat`**。`credit` 没有持仓、没有当日成交、`get_orders()` 返回 `None`。
7. **无幂等键**：超时重试无法区分「第一次其实成功了」，重复提交 = 重复下单。

## 3. 目标与边界

**目标**

- 面板内看到真实账户：资产、持仓（含可卖）、当日委托/成交、当日盈亏。
- 从面板发起人工买卖，预检与券商口径一致，结果可对账、可追溯。
- 自选一键同步实盘持仓标的，复用现有分组与行情列表。

**非目标（V1）**

- 不把券商成交写入模拟盘台账，不做模拟盘与实盘的净值对照/转单/同步。
- 不把实盘持仓导入持仓提醒（当前无需求）。
- 不做策略/信号自动实盘下单（P3，默认关闭）。
- 不做多券商、资金划转、融资融券专项流程、面板内撤单。
- 不做 pyphon 侧认证（Token/CORS/绑定），V1 按同机受信网络使用；需要时再单独加。
- 不做跨机直连：面板后端与 pyphon 必须同机（或同容器网络）；**不改变 pyphon 的端口绑定**。

## 4. 实盘账户模型

| pyphon 账户 | 含义 | 读取口径 | 买入路由 | 卖出路由 |
| --- | --- | --- | --- | --- |
| `normal` | 普通账户 | 资产/持仓/成交/委托都读 `normal` | 发 `normal` | 发 `normal` |
| `collat` | 信用账户的担保品子账户 | 资产/持仓/成交/委托都读 `collat` | 发 `collat` | 发 `collat` |
| `credit` | 信用账户的融资子账户 | 无持仓、无当日成交、无委托（方法为空实现） | 发 `credit`；pyphon 优先用担保品可用资金，不足才融资 | **不要发 `credit`**，持仓在 `collat` |
| `track_*` | 本地虚拟演练账户 | 资产/持仓为内存虚拟值（可用资金 `1e10`） | 仅演练，UI 显式标「虚拟」 | 同左 |

信用账户的展示与操作：

- UI 把 `collat + credit` 合并成一张「信用账户」卡片，分开展示：
  - 担保品可用资金 = `collat.available_money`（券商 `Zjkys`）；
  - 融资可用额度 = `credit.available_money`（券商 `Bzjkys`，由 `collat.on_assets_loaded` 同步）；
  - 持仓、市值、盈亏、成交、委托全部取 `collat`。
- 「信用买入」发 `account="credit"`，但**实际可能落到 `collat`**。P0 让 `/trade` 返回
  `account`（实际使用账户）与 `count`（实际数量），UI 必须显示这两项，不能假设。
- 无论买入实际走 `collat` 还是 `credit`（融资），**成交后的持仓都记在 `collat`**；
  持仓、成本、可卖、成交、委托一律读 `collat`，`credit` 只提供融资可用额度。
- 「信用卖出」发 `account="collat"`；`credit` 没有持仓可卖。
- `track_*` 默认不出现在账户选择器；进入「演练」模式才显示，且永不自动使用。

## 5. 总体方案

### 5.1 拓扑

```
React（实盘页 / 自选同步按钮）
  │  /api/custom/live-broker/*          ← 面板会话认证（Cookie），不开放 API Token
  ▼
FastAPI 面板  backend/app/custom/live_broker/
  routes.py    薄壳：校验、映射、错误码
  client.py    httpx.Client(base_url="http://127.0.0.1:5888", timeout=5, trust_env=False)
  service.py   当日快照 + 成交/委托推算、下单护栏、意图 WAL、对账
  │  配置存 data/user_data/secrets.json (0600)
  ▼
pyphon 127.0.0.1:5888（V1 不加认证）
  ▼
券商网页交易接口
```

前端**不直连** 5888：会绕过面板权限，也过不了 HTTPS/混合内容与跨机部署。

### 5.2 扩展与配置

- 后端 `EXTENSION_ID = "official.live-broker"`，`setup(registrar)` 里 `include_router(build_router())`；
  不新增后台轮询任务，也不设 TTL 自动刷新，只在明确请求时访问 pyphon。
- 面板自己的连接配置写 `secrets_store`：`live_broker_url`（默认 `http://127.0.0.1:5888`）。
  V1 不需要 Token，因此不存 `live_broker_token`。面板端点叫 `/settings`
  （**不叫 `/config`**，避免和 pyphon 设置页混淆），`GET /settings` 只返回 `{url}`。
- 佣金/税率不进 `secrets_store`（不是密钥），写 `data/user_data/live_broker.json`（§5.4）。
- `httpx` 关闭环境代理（`trust_env=False`），否则 `HTTP_PROXY` 会把 127.0.0.1 请求带偏。
- 所有端点保持 `required_scope(...) is None`：仅浏览器会话，不加入 API Token 白名单。

### 5.3 P0：pyphon 最小契约补丁（先决条件，约 100 行）

在 pyphon 仓库完成，不改面板：

1. **认证不做**：不加 Token、不改 CORS、不改 `host`；`/config` 也不改不删，继续留给
   pyphon 设置页。P0 只补交易契约。
2. `POST /trade` 返回真实结果：
   `{ok, sid, error, account, count, requested_account, requested_count, client_order_id}`。
   - `Account.trade` 返回 `{ok, sid, error}`，`handleTrade` 原样透传；
   - 券商 `Status != 0`、数量非法、资金不足都必须 `ok=false`；
   - `account`/`count` 返回实际路由与实际数量（信用账户切换、比例换算后）。
3. 修正比例分支：`final_count = 100 * (acount // 100 // count)`，向下取整到整百；
   `< 100` 时返回 `ok=false, error="available count too small"`，不再静默丢弃。
4. 新增 `GET /orders?account=`：复用 `get_orders()`，返回
   `{code, name, status, tradeType, price, count, dealCount, sid, time}`。
   状态至少覆盖 `已报/部成/已成/已撤/废单`，作为「已报/部成」可见与对账的基础。
5. 新增 `GET /positions?account=`（或 `/stocks?refresh=1`）：调用即刷新
   `get_assets_and_positions()` / `load_assets()`，**不做后台缓存**；面板只在页面打开、
   手动刷新、买卖预检时调用。
6. 保持 `/start` 为**人工登录入口**，不改成自动化触发；只修 `running=True` 的时序
   （登录校验成功后再置位）。面板不代理该端点。
7. 修 `emtrader.handleTrade` 的策略分支笔误（`addWatchStock` → `add_watch_stock`），避免 500。

> P0 未完成前只允许 P1 只读镜像，且持仓必须标注「登录时快照，可能有延迟」；
> 不开放下单。认证/网络防护等需要时再加，不在本期。

### 5.4 TSP 侧基本信息与费率（不新增 pyphon 接口）

- **是否启用信用账户**：面板开关（`credit_enabled`）与 `GET /status` 的 `accounts` 同时具备
  `collat`/`credit` 时才启用；关闭后不读信用账户持仓、自选同步跳过。未登录时仍显示未登录，
  不用空数据冒充。
- **佣金/最低佣金/印花税/过户费**：普通账户与信用账户各存一套（信用卡费率通常更高），
  统一在 TSP 设置页填写，存 `data/user_data/live_broker.json`。用途仅限**下单前的费用预估**，
  实际费用仍以券商对账单为准。旧版单套费率读取时自动视为两账户相同。
- 默认全部留空（按 0 预估）并在预检面板提示「费率未配置」；不为了预估而编造券商费率。
- 如果以后希望 pyphon 成为唯一权威，再加只读 `GET /info`（脱敏、不含密码/headers）；
  V1 不依赖该端点。

## 6. 数据契约与口径

`live_broker/service.py` 把券商原始字段翻译成面板口径，前端不再做换算：

```text
LiveAccount   {account, type(normal/collat/credit_group/track), total_assets,
               available_cash, financing_available, currency:"CNY", as_of}
LivePosition  {symbol(600519.SH | null), broker_code(600519), name, qty, available_qty,
               cost_price, last_price, market_value, pnl, pnl_pct,
               day_pnl, day_pnl_pct, price_source:"realtime|daily", as_of}
LiveDeal      {date, time, symbol, side(buy/sell), qty, price, amount,
               broker_sid, source:"broker"}
LiveOrder     {broker_sid, symbol, side, qty, filled_qty, price, status,
               account, created_at, source:"broker"}
LiveOrderIntent {client_order_id, created_at, symbol, side, qty, price,
               requested_account, actual_account?, state, broker_sid?,
               http_status?, error?}
LiveFeeConfig {commission_rate, min_commission, stamp_tax_rate, transfer_fee_rate,
               configured: bool}
```

未收录代码的持仓仍保留在列表里（`symbol=null`），warning 通过
`account + broker_code` 挂到对应个股行。

口径：

- **持仓/成本/可卖**来自券商；**现价**来自面板 `quote_service.get_enriched_today()` 的
  `raw_close`（交易时段且日期为当日），否则回退最近日线 raw close，与模拟盘同口径。
  不使用 pyphon 的 `latestPrice`。
- **当日盈亏** = `qty × (last_price - 昨收)`；昨收取 `repo` 的 raw close/涨跌停基准。
- **成交金额**按 `price × qty`，不扣费、不猜测费用；**预检**可按 TSP 的
  `LiveFeeConfig` 估算佣金/印花税/过户费，并明确标注「预估，实际以券商为准」。
  费率未配置时按 0 展示并提示，不用默认费率冒充真实费率。
- 金额与数量保留券商原值；不在展示层做「小于 1 就乘 100」式启发式换算。
- 账户「总资产/可用」按券商字段直出：普通 `pure_assets`，信用 `pure_assets = 总资产 - 总负债`，
  另列担保品可用资金与融资可用额度，不合并成一个模糊数字。

## 7. 读路径：一次快照 + 当日推算，不轮询

- **不做后台轮询、不做 TTL 自动刷新**。只在三个时机访问 pyphon：
  1. 打开实盘页 / 点「刷新」；
  2. 每笔买卖的预检；
  3. 用户手动触发对账。
- 打开页面或刷新时取一份当日 `baseline`（按账户，存进程内内存，不落盘）：
  `/status`、`/assets`、`/positions?refresh=1`（`normal`/`collat`）、`/deals`、`/orders`。
- 盘中展示用 `baseline + 当日成交 + 已报委托` 推算，不反复查券商：
  - `qty_est = baseline.qty + 当日买入成交 - 当日卖出成交`；
  - `available_est = baseline.available_qty - 当日卖出成交 - 待成交卖出`（当日买入仍按 T+1 不可卖）；
  - `cash_est = baseline.available_cash - 买入成交金额 - 待成交买入金额 + 卖出成交金额`；
  - 费用只在预检中按 TSP 费率估算，推算视图标注「估算」。
- baseline 之后的成交不会实时可见；刷新前只把面板自己已接受的委托按「已报」计入待成交，
  不假设它已成交，也不按成交价扣减持仓/现金。
- `baseline` 之后新增的委托来自面板自己的意图 WAL；成交状态在下一次刷新对账时才更新。
  因此**盘中持仓/可用/现金都是估算值**，UI 必须标注，不能当作券商实时值。
- **买卖前各查一次**：强制刷新目标账户的 `/positions?refresh=1` 与 `/assets`，
  用刷新结果做可卖/资金预检；查询失败直接拒绝下单，不拿旧 baseline 硬发。
- pyphon 不可达 / 返回 `error` / 未登录：返回
  `503 {code:"broker_unreachable"|"broker_not_running"}`，前端显示状态条，
  **不静默降级成空数据或旧快照**。
- 对账与成交事件在刷新时补做：把新出现的 `/deals` 与上次比对，按 `broker_sid` 去重后补发
  `source="live"` 事件。**不承诺实时成交回推**；15:00 后刷新一次做当日最终对账。
- 前端 TanStack Query 用 `refetchInterval: false`、`staleTime: Infinity`，
  刷新按钮显式 `invalidate`；不在组件里 `setInterval`。

## 8. 写路径（下单护栏，借鉴模拟盘的订单语义）

```
前端确认（展示预检结果）
  → POST /api/custom/live-broker/orders
  → 预检前查一次目标账户 /positions?refresh=1 + /assets（失败即拒绝）
  → 校验（符号/资产类型/整百/可卖/资金/涨跌停/时段/账户白名单）
  → 单飞锁（per-account Lock）+ 重复指纹检查
  → 写意图 WAL (state=submitting)
  → pyphon POST /trade（超时 5s，绝不自动重试）
  → 200 且 ok=true: state=accepted(已报)，记 broker_sid
  → 200 且 ok=false: state=rejected，回传券商原因
  → 超时/网络错误: state=unknown，回传「结果未知，请到券商端确认」
  → 不轮询：下次手动刷新/重新打开时按 broker_sid 匹配 /orders 与 /deals
  → 对账到新成交后补发 source="live" 事件，走既有 alert_store/SSE/Webhook
```

- 意图 WAL：`data/user_data/live/<account>/intents.jsonl`，append-only、原子写；
  只用于幂等/审计，**不是账本**，持仓与收益始终以券商为准。
- 幂等：客户端生成 `client_order_id`，P0 的 `/trade` 原样回传；面板单飞锁 + 30s 同指纹
  `(account,symbol,side,qty,price)` 拒绝重复。`unknown` 状态只提示人工核对，不自动重试。
- 不把 HTTP 200 当成交；不显示「已成交」，只显示「已报/部成/已成」。
- 数量与价格：
  - 买入/卖出都是 **整百股、≥100**；卖出 ≤ 预检刷新的 `available_qty`；永不发 `<10` 或 `0`。
  - 比例快捷输入（1/2、1/3……）只把 `count=2/3/...` 发给 pyphon，UI 明示
    「最终数量由券商计算」，并以 `/trade` 回执的 `count` 为准。
  - `price=0` 表示 pyphon 用东财快照的买五/卖五定价，不是交易所市价；UI 必须写明「对手价」。
  - 限价单用 `app.price_limits` + 昨日 raw 收盘预检涨跌停；市价单不预检，由券商回执体现。
- 时段：面板交易日历 + 连续竞价判断；非交易时段不下单，只提示「下一交易日」。
- 账户白名单：`normal`、`collat`、`credit` 可选；`track_*` 仅在演练模式可选。
- **不做面板内撤单**：错单只能去券商端撤；UI 在提交前明确提示。

## 9. 与既有功能的交互

### 9.1 自选：同步实盘标的（V1 唯一新增交互）

- 入口：实盘页「同步到自选」按钮，以及自选「批量导入」对话框里的「从实盘导入」。
  两个入口各自独立：共用候选列表组件（信息/控制区、勾选、跳过展示、分组选择与
  `useImportCandidates` 落库），但各自维护账户/基金/选择/分组状态，不互相打开对方的弹窗。
- 数据口径：两个入口都一次拉全（`accounts: ["normal","collat"]`、`exclude_funds: false`）。
  候选列表顶部的账户单选（仅信用账户启用时出现）与「导入基金/ETF」开关只在前端过滤展示，
  切换不重新请求券商；确认时只导入当前可见且勾选的候选。
- 列表布局（两处一致）：信息与控制区（可选账户单选 / 条数信息 + 基金开关 + 全选）→ 候选列表
  （行内不显示右侧箭头与目标分组）→ 分组选择。
- 分组：`实盘·普通` / `实盘·信用` 作为虚拟标签，按候选实际出现的分组生成；
  默认只选中当前账户对应的那一个（两个都已创建并同时显示时也只默认选中当前账户的）。
  分组不存在时在确认导入时自动创建，已存在时复用。为避免两个虚拟标签同时出现，
  未创建的分组只显示当前选中账户对应的那一个；已创建的分组始终显示。
  信用标签只在信用账户启用（后端返回 collat）时出现。
  用户可再勾选其它已有分组，实盘候选会同时并入这些分组。
  从某个实盘分组页打开批量导入时，该分组直接作为实盘标签的选中项（不再额外留在目标分组 id 里），
  取消勾选后不会写入该分组。
- 新端点 `POST /api/custom/live-broker/watchlist/sync`，请求：
  `{accounts?: ["normal","collat"], exclude_funds?: true, dry_run?: bool}`
  （`exclude_funds` 默认 `true`；面板入口固定传 `false` 由前端过滤）。返回：
  `{groups: [{account, group_id, group_name, added: [symbol], existing: [symbol],
    candidates: [{code, symbol, name, matched, already_in_watchlist, is_fund, reason?}]}],
    skipped: [{account, code, symbol?, name?, reason}]}`。
  `candidates` 供前端候选列表使用（`matched=false` 带 `reason`，如排除的基金）。
- 基金判定：用面板 `repo.resolve_asset_type(symbol)`；`etf`/`index` 视为基金，
  查不到类型时名称含 `ETF` / `LOF` / `基金` 也按基金处理。只有 `stock` 默认加入。
- 实现约束（重要）：
  - **只增不删**。券商已清仓的标的不会从自选移除；删除由用户手动操作。
  - 只用持仓（`qty > 0`），不导入 pyphon 的 watching 列表（那来自旧 `fha` 数据服务，
    直接导入会污染自选）。
  - 同一标的在两个账户都有持仓时，同时打上 `实盘·普通` 与 `实盘·信用` 两个分组标签
    （自选本身是多值分组），不复制成两条自选。
  - `watchlist.add_batch` 会重写已有标的的 `note/added_at`。对**已存在**的标的必须走
    `watchlist.add_to_group`，只补分组，避免覆盖用户备注；只有新标的使用 `add_batch`。
  - 6 位代码 → 面板 `600519.SH` 用面板标的表反查；查不到的写入 `skipped`，
    不按前缀猜后缀。
- 不做：自选行内常驻持仓徽标/浮盈列（需要改核心表格，V1 不做）；反向写 pyphon。

### 9.2 模拟盘：不同步，只借鉴操作与触发方式

**明确不做**

- 不同步账户、不合并持仓/净值/成交，不把实盘成交写进 `fills.jsonl`。
- 不做模拟盘与实盘的对照页，不做「模拟单转实盘」，不共享账户或规则。
- 模拟盘仍是「用真实行情验证策略」的独立沙盘。

**借鉴到实盘的部分**

| 模拟盘机制 | 实盘对应 |
| --- | --- |
| 订单字段与状态机：`id/side/qty/order_type/status(pending→filled/cancelled/expired)/ref_price/source/created_at` | 意图 WAL 用 `client_order_id` + `submitting/accepted/partial/filled/cancelled/rejected/unknown`；本地状态只反映「已知信息」，最终以券商为准 |
| 下单预检：可卖（T+1）、资金占用、涨跌停、整百股、同标 pending 卖出占用额度 | 同样在发单前做一次；可卖改问券商 `available_qty`，资金改问券商可用资金/融资额度 |
| 成交事件 `{source,type,symbol,side,qty,price,ts,...}` 走告警管道 | 实盘事件 `source="live"`，复用同一管道 |
| `paper_auto` 监听监控事件、按 `match_kind/match_id/side` 匹配，带 `cooldown_days`、`max_positions`、`size_mode(fixed_amount/pct_equity)`、`order_type` | P3 的 `live_auto` 复用这套匹配与仓位语义，但使用独立规则库、独立存储、独立开关 |
| 事件触发的入场/出场：`buy_signal/pool_entry → buy`，`sell_signal/pool_exit → sell`，`side=auto` 跟随信号 | 同一事件源；P3 不设单笔/单日金额上限，也不做人工审批；只保留全局 kill switch、标的白名单、默认 dry-run 与冷却。`max_positions` 属于策略规则可选字段，不作为强制风控 |

**不借鉴**：虚拟撮合、用收盘价成交、按 `fills.jsonl` 重放净值、模拟盘的 `next_open/close`
语义直接平移。实盘只有「限价」和「对手价（`price=0`）」两种。

### 9.3 持仓提醒：暂无需求，仅参考派生规则模式

- 当前不实现「实盘持仓 → lots 批次」导入，不改 `LotModel`，不加 `source=broker` 字段。
- 可参考的是它的链路：`lots.lot_to_rules` 为每个批次派生
  `{id}_p`（止盈止损，price）与 `{id}_d`（到期，date）两条 `monitor_rules`，
  再由 `quote_service._evaluate_monitors` 产出告警事件。
- 未来若做实盘信号触发，可以让 `live_auto` 消费同一批监控事件（或从持仓批次派生规则），
  但**规则存储与执行必须独立**，不能借道 `lots` 写实盘订单。

## 10. 面板 API（`/api/custom/live-broker`）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/settings` | 面板侧连接配置 `{url}` |
| PUT | `/settings` | 写 `secrets_store` 的 url，测试连通性 |
| GET | `/settings/fees` | 普通/信用两套费率 + 信用账户开关（TSP 侧配置） |
| PUT | `/settings/fees` | 写 `data/user_data/live_broker.json` |
| GET | `/status` | pyphon 状态 + 面板连通性 + 是否已登录 + 信用账户是否启用 |
| GET | `/overview` | 一次快照（持仓 + 当日成交 + 委托；P1 不推算） |
| GET | `/positions` | 持仓快照（可卖、成本、现价、价格来源）；调用即刷新 |
| GET | `/deals` | 当日成交（P1 只支持当日） |
| GET | `/orders` | 券商委托状态（P1 无本地意图） |
| POST | `/orders` | **P2 未实现**：下单（预检前刷新一次 + 幂等 + 意图 WAL + 不重试） |
| POST | `/watchlist/sync` | 预览/应用「实盘持仓 → 自选」（§9.1） |
| GET | `/health` | 配置存在、pyphon 可达、是否已登录；不进开放契约 |

约定：

- 全部走面板会话认证；**不加入** `api_gateway._RULES`。未来若开放，新增 `live:trade` scope
  且保持本机限制，双重门禁。
- 错误码：`400` 参数/口径非法、`409` 重复提交/状态冲突、`503` pyphon 不可达或未登录；
  文案中文，不含 URL/令牌/完整 payload。
- `/api/custom/*` 不在 tier=a 开放面，`test_openapi_contract.py` 无需改。

## 11. 前端

- 新导航页「实盘」（`frontend/src/custom/live/extension.tsx`，P1 已实现）：
  状态条（未连接/未登录/交易中/非交易时段）、可点选的资产卡（只选中一个账户时过滤持仓）、
  持仓表（可卖/成本/现价/市值/浮盈/当日盈亏，表头可排序）、当日委托。P1 无下单面板。
- 个股级 warning（未收录代码、暂无最新价等）以圆点挂在持仓行上，hover 显示原因；
  未收录代码的持仓保留在表中，不静默丢弃。
- 登录态判定：pyphon `/status.running` 只表示盘中调度是否在运行（收盘置 `closed`，
  `on_trade_closed`），收盘后仍可用会话查 `/positions`。面板只在 `/status.accounts`
  不含 `normal` 时判未登录；`/positions` 返回 `assets=null`（会话过期）才报
  `broker_not_logged_in`，不因 `running=false` 拒绝读取已存在的持仓。
- **无自动刷新**：进页面加载一次；顶部只放「刷新」按钮；持仓/现金旁标注「盘中估算」，
  并把 `as_of` 显示出来。TanStack Query `refetchInterval: false`。
- 「设置」区：面板连接 URL（`/settings`），以及佣金/最低佣金/印花税/过户费
  （`/settings/fees`）。费率留空时预检显示「未配置，按 0 预估」。
- P1 只读版本不显示下单按钮；P2 打开。
- 插槽：`watchlist.import.source`（批量导入对话框里的「从实盘导入」入口，把实盘持仓并入同一候选列表，
  读普通+信用（信用受开关门控）、含基金并带 `is_fund`；候选列表顶部的账户/基金过滤与虚拟分组标签
  `实盘·普通` / `实盘·信用` 由共享组件渲染，确认时按账户建组）。实盘页「同步到自选」是独立弹窗，
  同样复用候选列表 + 分组选择组件，不打开批量导入对话框。
- 插槽 `stock-preview.footer`（P2 买卖入口）。
- 查询键与类型放在扩展内部 `frontend/src/custom/live/api.ts`，不进入核心
  `lib/api.ts` / `lib/queryKeys.ts`（核心查询键是共享面，扩展不应扩大其冻结范围）。
- 下单面板必须展示：预检结果（数量/参考价/预估金额/预估费用/可卖/可用资金/融资额度）、
  `price=0` 的实际含义（对手价）、信用买入可能落到担保品账户、提交后面板不可撤单。
- 状态条明确「交易时段由 pyphon 自动登录」；不在面板放「启动交易」按钮。

## 12. 分期与验收

| 阶段 | 内容 | 验收（可执行） |
| --- | --- | --- |
| P0 | pyphon 补丁（§5.3） | 不改认证/端口绑定；`/trade` 失败返回 `ok=false`；`/orders` 能看到已报/部成；`/positions` 调用即刷新；`count=2` 返回整百且回执含实际数量 |
| P1 | 只读镜像 + 实盘页 + 自选同步 | 断网/未登录/未配置三种态有明确 UI；持仓现价与 `enriched.raw_close` 一致；**无后台轮询**（除页面打开/手动刷新/买卖预检外不访问 pyphon）；同步按 `normal`/`collat` 分到两组、默认排除基金、不覆盖备注、只增不删；`pnpm build` 通过 |
| P2 | 人工下单 + 意图 WAL + 对账 | 每次下单前只查一次持仓/资产；重复点击只产生一条意图；超时显示「结果未知」且不重试；信用买入回执显示实际账户；手动刷新对账后 SSE/alert_store 补发一条 `live fill`，不声称实时 |
| P3 | 事件驱动自动实盘（默认关闭） | 冷却/白名单/kill switch 生效；不设单笔/单日金额上限、不做审批；dry-run 只出事件不下单；规则库与模拟盘完全隔离 |

P1 落地位置（2026-11-05）：

- 后端 `backend/app/custom/live_broker/`（`client.py` / `settings.py` / `service.py` / `routes.py`），
  只调用 pyphon `/status`、`/positions`、`/deals`、`/orders`，不碰 `/config`、`/start`、`/trade`。
- 前端 `frontend/src/custom/live/`（`api.ts` / `extension.tsx`），扩展内部查询键，
  `refetchInterval: false`、`staleTime: Infinity`，只由刷新按钮失效。
- 验证：`backend/tests/test_live_broker.py` 10 passed；`frontend` 13 passed（实盘页 8 + 实盘设置 1 + 导入候选 1 + 认证跳转 3）；`pnpm build` 通过；
  对运行中的 pyphon 实测 `/status`、`/overview`（58 持仓 / 14 委托 / 10 成交）与
  `/watchlist/sync` dry-run（normal 7、collat 51、13 条未收录/排除）均正常。
- 错误边界：前端跳登录只看 HTTP 状态（401，或 403 `NOT_INITIALIZED`），不再按「未登录」
  文案判断；pyphon 未登录的 503 只显示在实盘页，不会把用户带到 /login。

## 13. 测试矩阵

后端（`backend/tests/test_live_broker.py`，httpx MockTransport，不打真实网络）：

- 符号映射：`.SH/.SZ/.BJ`、查不到后缀时 `skipped`、非 6 位拒绝；`exclude_funds=true`
  时 ETF/指数/名称含 `ETF/LOF/基金` 的标的不加入，`false` 时 ETF 可加入。
- 数量：0/50/99/100/150/可卖不足/非整百；确认发往 pyphon 的永远是整百股；
  比例模式回执的 `count` 被原样展示，不自行换算。
- 价格与资金：涨跌停边界、`price=0` 跳过限价预检、资金不足拒绝、费率未配置时按 0 预估并提示。
- 状态：pyphon 未运行、连不上、返回 `{error}`、`ok=false`、超时 → 四种映射互不混淆，
  且不写「已成交」。
- 账户：`credit` 买入回执 `account=collat` 时 UI 显示实际账户；`credit` 卖出被前端拒绝。
- 幂等：同 `client_order_id` 只发一次；同指纹 30s 内 409；`unknown` 不自动重试。
- 读路径：页面打开/手动刷新各触发一次快照；盘中不再访问 pyphon；买卖预检各多查一次；
  推算视图在成交/委托变化后按 `qty_est/available_est/cash_est` 正确更新。
- 对账：刷新时按 `sid` 匹配；多笔同 code 不串行；重复刷新只补发一条成交事件。
- 自选同步：按账户建/复用 `实盘·普通`、`实盘·信用`；同一标的两账户都有持仓时有两个分组；
  新标的走 `add_batch`、已有标的走 `add_to_group` 且备注不变；只增不删；
  `dry_run` 不写盘；`track_*` 默认不同步。
- 边界：`/settings` 只返回 url；确认代码不调用 pyphon `/config`、不向 pyphon 发送认证头；
  `required_scope("GET", "/api/custom/live-broker/orders") is None`；日志不含密码/完整 payload。

前端（vitest，jsdom）：下单表单禁用原因、T+1 可卖上限、状态条四态、
自选同步的分组/排除基金开关与预览差异展示、无自动轮询。

## 14. 风险与待确认

| 风险 | 处置 |
| --- | --- |
| pyphon 无认证、端口保持对外绑定 | **V1 接受该风险**，按同机/受信网络部署；不把 5888 暴露到公网；面板只代理必要端点；等需要时再加 Token/CORS/绑定 |
| pyphon `/config` 会返回账号/密码/headers | 面板**不读写**该路由；只留给 pyphon 设置页；同机受信假设下不额外处理 |
| 无下单回执导致「以为买了其实没买」 | P0 改 `/trade` 返回；只显示「已报/待回报」，不显示「已成交」 |
| 不做面板内撤单 | 下错只能去券商端；UI 在提交前明确提示，P0 加 `/orders` 仅为查看/对账 |
| 不轮询导致盘中持仓/可用是估算值 | 页面标注「盘中估算」；买卖前强制刷新一次；15:00 后手动刷新做最终对账 |
| 超时重复下单 | 意图 WAL + 单飞锁 + 不自动重试 + `client_order_id` |
| `credit` 买入被静默改走 `collat` | UI 固定显示实际账户与两笔可用资金；不隐藏路由 |
| 比例模式产生非整百数量 | P0 改为向下取整到整百并返回实际数量；面板默认绝对股数 |
| `track_*` 虚拟账户与真实账户同 API | 账户选择器显式标注「虚拟/实盘」，默认不显示 `track_*` |
| 费率配置不全会低估买入成本 | 预检显示「费率未配置，按 0 预估」；资金不足仍由券商拒单，不因预估放宽校验 |

待确认（不阻塞 P0/P1）：

1. 自动触发（P3）是否在近期范围；若在，是否先长期 dry-run。
2. 自选同步的分组名是否固定为 `实盘·普通` / `实盘·信用`，还是允许用户在设置里改名。
