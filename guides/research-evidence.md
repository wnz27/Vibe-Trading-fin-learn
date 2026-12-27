# 从归档复盘核对三端行情

在项目中打开指定修订的 Filed review，点「查看数据证据」。默认读取这次归档的冻结成交线。调整 UTC 区间和决策时刻，查看逐根行情、v2 实收值和 Vela 原始蜡烛。选中成交可定位对应分钟。切换标的和版本只影响这个窗口。「返回原复盘」恢复原选择。核对通过只说明所选行情相符。

## 接入已有项目

- 在 Vibe 环境安装可选依赖 `evidence`，例如 `uv pip install 'psycopg[binary]>=3.2,<4'`。给发布进程和服务配置 `VIBE_EVIDENCE_DSN`、`VIBE_EVIDENCE_V2_PYTHON` 和 `VIBE_EVIDENCE_V2_ROOT`。后两者分别是独立 NautilusTrader v2 解释器和源码目录的绝对路径。保留 Vibe 自带的 NautilusTrader 版本。Vela 随前端依赖本地加载。
- PostgreSQL 只索引版本、授权范围和引用。首次发布或重建时建表。备份 Vibe 项目归档、运行目录下的 `evidence/objects` 和 `evidence/published`，另行保留 P1 原始凭据和私有账本。服务沿用项目 API 的认证边界，按项目校验发布凭据。不要将私有目录挂到静态服务。
- 以下命令在仓库根目录运行，设置 `PYTHONPATH="$PWD/agent"`。发布由操作员执行。只读 API 没有发布、交易或触发策略的入口。

```sh
python -m src.evidence.daily --project "$PROJECT" --root "$PUBLIC" --registry "$PRIVATE" \
  --series "$SERIES" --date "$CLOSED_DAY"
python -m src.evidence publish --project "$PROJECT" "$BUNDLE"
python -m src.evidence rebuild
```

第一条用于已完成且已导出摘要的模拟日账。发布前会核对原始摘要、冻结输入、Catalog 读回、实收凭据和账本。新 OKX 序列可将 `okx.definition` 从交易所规则生成的 JSON 传给 `src.nautilus_daily.okx_daily --instrument`。一个序列固定一个定义。旧序列保留原冻结代码和规则，升级生产代码须用新序列。只有旧摘要且缺少实收凭据的复盘显示未关联。

第二条每次接收一份 JSON。行情用 `kind=catalog`，财报和新闻分别用 `fundamentals`、`news`，字段为 `instrument`、`series`、`rows`。修订另加 `previous` 和 `reason`。股票由发布者提供交易所时段、停牌和当时可用的复权依据。独立研究用 `kind=research`、`filed_reference`、`market`、`events` 和 `cutoff`，引用同一标的已发布的版本。完整字段见[股票样本](../agent/tests/evidence_equity_sample.py)与[永续样本](../agent/tests/evidence_acceptance.py)。第三条从本地发布凭据重建当前归档的索引，不联网取数或重跑策略。

### 只读查询

以 `/api/projects/{project_id}/evidence` 为前缀。时刻均为 UTC 毫秒，按开盘时间取左闭右开区间，整根最早在收盘确认时可用。

| GET 路径 | 查询参数 | 结果 |
| --- | --- | --- |
| 前缀本身 | 必填 `filed_reference`，可选 `snapshot_id`、`start`、`end`、`cutoff` | 选择、覆盖、缺口、逐根值和关联研究 |
| `/{snapshot_id}/references` | 可选 `start`、`end` | 本项目内与区间相交的输入和研究引用 |
| `/runs/{run_id}` | 必填 `path_id`、`freeze_id`，可选 `sequence` | 模拟运行、持仓与指定成交 |

## 离线复现

准备已安装依赖的 Vibe 和独立 v2 环境、PostgreSQL 命令行工具、Node 25、Chrome 和已执行过 `npm ci` 的 frontend。独立 v2 需包含 P1 的 `examples.backtest.perp_tranche`。下列命令使用同一 Bash 会话，在私有临时目录运行，数据库只监听本地 Unix 套接字。使用合成行情、模拟公开接口、暂停的 P1 接收任务和关闭生命周期任务的 API。不要指向生产目录。

```bash
source .venv/bin/activate
umask 077
export WORK="$(mktemp -d)"
NT="$(cd ../nautilus_trader-fin-learn-k7 && pwd)"
export VIBE_EVIDENCE_V2_ROOT="$NT" VIBE_EVIDENCE_V2_PYTHON="$NT/python/.venv/bin/python"
export VIBE_TRADING_HOME="$WORK/home" VIBE_NAUTILUS_ROOT="$WORK/public" PYTHONPATH="$PWD/agent"
export VIBE_EVIDENCE_DSN="host=$WORK port=53928 dbname=postgres"
initdb -A trust -D "$WORK/pg" --locale=C -E UTF8
pg_ctl -D "$WORK/pg" -l "$WORK/pg.log" -o "-k $WORK -p 53928 -h ''" start
PYTHONDONTWRITEBYTECODE=1 PYTEST_ADDOPTS="-p no:cacheprovider" PYTHONPATH="$NT:$NT/python:$PWD/agent" \
  "$VIBE_EVIDENCE_V2_PYTHON" agent/tests/evidence_daily_sample.py "$WORK"
export VIBE_EVIDENCE_TEST_VALIDATION="$WORK/validation/validation.json"
python agent/tests/evidence_acceptance.py "$WORK"
python agent/tests/evidence_equity_sample.py "$WORK/stock.json" > "$WORK/stock-context.json"
python -m uvicorn api_server:app --host 127.0.0.1 --port 53935 --lifespan off > "$WORK/api.log" 2>&1 &
API_PID=$!
(cd frontend && VITE_API_URL=http://127.0.0.1:53935 exec node node_modules/vite/bin/vite.js --host 127.0.0.1 --port 17052 --strictPort) > "$WORK/web.log" 2>&1 &
WEB_PID=$!
curl --retry 15 --retry-connrefused --retry-delay 1 -fsS http://127.0.0.1:17052/ -o /dev/null
python agent/tests/evidence_acceptance.py "$WORK" --third
python agent/tests/evidence_acceptance.py "$WORK" --verify
evidence_url() {
  python -c 'import json,sys; c=json.load(open(sys.argv[1])); print("http://127.0.0.1:17052/projects/"+c["project_id"]+"?note="+c["filed_reference"])' "$1"
}
node frontend/test/evidence.mjs "$(evidence_url "$WORK/context.json")" "$WORK/expected.json"
node frontend/test/evidence.mjs "$(evidence_url "$WORK/stock-context.json")" "$WORK/stock.json"
python -m pytest -q agent/tests/test_evidence_*.py
(cd frontend && npm run test -- --run src/lib/__tests__/evidence.test.ts src/components/projects/__tests__/Evidence.test.tsx)
```

故障演练只停止上述临时实例。用 `evidence_url "$WORK/context.json"` 输出的地址复查原文。停库时证据显示暂不可用，Reports 仍可导出原版。恢复后再次检查反查和导出。

```bash
pg_ctl -D "$WORK/pg" stop -m fast
# 查看原文及证据状态，再启动并重建
pg_ctl -D "$WORK/pg" -l "$WORK/pg.log" -o "-k $WORK -p 53928 -h ''" start
python -m src.evidence rebuild
python agent/tests/evidence_acceptance.py "$WORK" --verify
kill "$WEB_PID" "$API_PID"
pg_ctl -D "$WORK/pg" stop -m fast
```

## 离线核对记录

本次模拟项目为 `prj_172725d86ddd`，D+1 原版为 `note_a28b4f13ae25_r1@2e1f036c684d04b3e762ca8eefa9ab8f57b37abc7534f5ca4cea080ce40b97ca`。研究日为 2026-01-03，摘要修订 1。股票项目为 `prj_8ecfad5ebd16`，原版为 `note_12de13df0d95_r1@7118eb3d9cfed76bf1be604fae18064dcf6315d1917d44139000f064bbeac5ee`。每次重建样本会产生新的项目、运行和随机合约。

| 反查项 | 核对结果 |
| --- | --- |
| 上游运行和路径 | `run-1c741e7d2dad4fcfa532e82eae692c4c` · `BTCUSDT-50000-okx-default` |
| 冻结版本 | `a0bd55cc9d2c57c9c212057247fa1d38b7ba59693f9597b342bec1660e3506fc` |
| 策略版本 | `c91c8d94b81998a8f837d018cd116d13cf1e9a0a2e42a281dc97be54f199026d` |
| 输入 | 成交、标记价、90 天小时预热、资金费和盘口均反查到 D+1 归档修订 |
| 成交 | 事件 23 成交价 111.1，仓位从 0 到 443.2943，同分钟收盘 111.0 |

永续取 2026-01-02 00:00 至 01-04 00:00 UTC，顺序 BTC → ETH → 运行中登记的 T06BC2A → 返回 BTC。股票取 2025-01-02 20:57 至 01-03 14:32 UTC。浏览器阻断外部请求，逐页读取明细、v2 实收和 Vela 十字光标，分别与独立预期比对。

| 成交分钟线 | snapshot_id | Vibe | v2 | Vela | 差异 |
| --- | --- | ---: | ---: | ---: | ---: |
| BTC-USDT-SWAP.OKX | `b38a4a339100a1ca327d5a831f5bc771d5eee8c1524b2d20dffd77c9ac40f6b9` | 2880 | 2880 | 2880 | 0 |
| ETH-USDT-SWAP.OKX | `8498a49c755c184d6e53b51eed3a10648e206635e07eb296040e36f6725f92d7` | 2880 | 2880 | 2880 | 0 |
| T06BC2A-USDT-SWAP.OKX | `8eebf7d7fe11c9c7bb3a191630858be3908700a5d8a11c193ec69d896cf05113` | 2880 | 2880 | 2880 | 0 |
| SYNC.XNYS 前复权 | `9e747d3269af2351fb4234d287c5015c4fb9b41013086fdbb357544669059e56` | 4 | 4 | 4 | 0 |

D 日原版只见 1440 根。跨日窗口在 23:59:59、00:00、00:01 分别可见 1、2、3 根，前两根合计 0.17 BTC。返回原复盘后报告导出逐字节不变。实停 PostgreSQL 时原版导出成功，证据返回不可用。重启并从凭据重建后，完整查询结果与故障前相同。

浏览器实读覆盖主路径和切换。其余边界由 API、独立 v2、存储和前端组件测试分别验证，包括缺柱、错误精度、晚到更正、跨日持仓、盘口单独修订、披露日期精度、新闻截断、项目撤权、发布中断和迟到响应。
