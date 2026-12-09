# AI 开发入口

改代码前先完整读 [`CONTRIBUTING.md`](CONTRIBUTING.md)：架构、数据契约、数据源插件化、缓存/并发、验证矩阵、PR 与复审标准都在那里。做二次开发、前端插槽、后端可替换策略、页面/数据源插件或上游升级兼容时，再读 [`docs/secondary-development.md`](docs/secondary-development.md)（区分"已可用"与"按需扩展"，不要按设计示例虚构 API）。

## 常用命令

```bash
./dev.sh                                  # 后端 :3018 + 前端 :3011；Windows: .\dev.ps1
                                          # 会先结束同端口旧后端和占用端口的进程

cd backend
uv sync --extra dev --frozen              # 首次/CI 同款。缺 dev extra 时 `uv run pytest` 会静默回退到系统 pytest，报 No module named 'app'
uv run pytest tests/test_x.py -q          # 单个文件/用例
uv run pytest tests -q                    # CI 全量
uv run ruff check app/path.py tests/path.py   # CI 不跑 ruff；存量文件有既有告警，只保证改动文件不新增

cd frontend
NODE_ENV=development pnpm install --frozen-lockfile  # 本机 shell 带 NODE_ENV=production 时会跳过 devDependencies（tsc/vitest 缺失）
pnpm build                                # = tsc -b && vite build；前端唯一 CI 门禁，也是类型检查
NODE_ENV=development pnpm exec vitest run src/components/Modal.test.tsx   # 测试文件头用 `// @vitest-environment jsdom`；生产构建下 React 拒绝 act()
                                          # `pnpm lint` 当前跑不了：仓库未安装/未配置 eslint

python3 scripts/sync_versions.py          # 版本唯一权威 = frontend/package.json；改版本后同步 VERSION/backend pyproject/_FALLBACK_VERSION
git diff --check
git commit -s                             # 每个提交必须有 Signed-off-by；CI dco.yml 会拦
```

## 结构要点

- 单 FastAPI 应用 `backend/app/main.py`，生产环境同时托管 `frontend/dist`；开发时 Vite 把 `/api`、`/health` 代理到后端。
- 数据只能沿 provider → services 同步/标准化 → DataStore/KlineRepository/Parquet → indicators/enriched → strategy/backtest → API/SSE → `frontend/src/lib/api.ts` + TanStack Query 流动。API/页面层不得绕过仓库直接读数据源或文件。
- 数据源能力以 `backend/app/data_providers/capabilities.py` 注册表 + `/api/settings/capability-matrix` 为单一权威；前端不硬编码能力清单，页面门控看 `usable`，缺能力时引导到数据源配置。
- 核心四只指数固定于 `backend/app/services/index_const.py`，展示层不走能力路由。
- `/api/openapi.json?tier=a` 是开放契约：端点集合变化必须同步 `backend/tests/test_openapi_contract.py` 的冻结快照。
- Polars 锁 `>=1.44,<1.45`，升级前重跑 `backend/scripts/stress_polars_concurrency.py`；`vectorbt`、`pywebview` 是可选 extras，主流程不得依赖。
- 页面插件模板 `frontend/page-pack-template`（单文件 ES module，契约 `docs/page-sdk.md`）；源码扩展入口 `frontend/src/custom/`、`backend/app/custom/`。
- `mcp-server/` 是独立 uv 项目，只是面板开放接口的薄桥；`tiers.yaml` 只用于 UI/探测展示，业务代码只读运行时 CapabilitySet。
- `data/`、`.env` 不入库；`DATA_DIR` 覆盖数据目录。禁止提交本地数据、密钥、机器绝对路径。

## 最容易踩的数据口径

- `change_pct`：自定义实时源入口是小数（`0.0366` = 3.66%），指数展示缓存存在百分数口径，不能直接复用。
- `turnover_rate`：实时源入口小数（`0.05`），enriched 百分数（`5`）。
- enriched 的 `open/high/low/close` 是前复权；`raw_close/raw_high/raw_low` 不复权；涨跌停判断用原始价。
- 分钟 K 的 `datetime` 是北京时间 naive 墙钟；窗口/前 N 日按交易日，不用自然日。
- 新增跨边界换算必须加单测；禁止"小于 1 就乘 100"这类启发式。

细节以 `CONTRIBUTING.md` §3 为准。
