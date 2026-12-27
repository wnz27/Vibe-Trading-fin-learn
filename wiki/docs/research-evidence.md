# 从归档复盘核对三端行情

在项目中打开指定修订的 Filed review，点「查看数据依据」。默认读取这次归档的冻结成交线。调整 UTC 区间和决策时刻，查看逐根行情、v2 实收值和 Vela 原始蜡烛。选中成交可定位对应分钟。切换标的和版本只影响这个窗口。「返回原复盘」恢复原选择。显式起草研究时沿用当前标的和快照，草稿需自行确认发送。核对通过只说明所选行情相符。

## 接入已有项目

- 在 Vibe 环境安装可选依赖 `evidence`，例如 `uv pip install 'psycopg[binary]>=3.2,<4'`。给发布进程和服务配置 `VIBE_EVIDENCE_DSN`、`VIBE_EVIDENCE_V2_PYTHON` 和 `VIBE_EVIDENCE_V2_ROOT`。后两者分别是独立 NautilusTrader v2 解释器和源码目录的绝对路径。保留 Vibe 自带的 NautilusTrader 版本。Vela 随前端依赖本地加载。
- PostgreSQL 只索引版本、授权范围和引用。首次发布或重建时建表。备份 Vibe 项目归档、运行目录下的 `evidence/objects`、`evidence/published` 和独立采集日志 `evidence/attempts`，另行保留 P1 原始凭据和私有账本。服务沿用项目 API 的认证边界，按项目校验发布凭据。不要将私有目录挂到静态服务。
- 以下命令在仓库根目录运行，设置 `PYTHONPATH="$PWD/agent"`。发布由操作员执行。只读 API 没有发布、交易或触发策略的入口。

```sh
python -m src.evidence.daily --project "$PROJECT" --root "$PUBLIC" --registry "$PRIVATE" \
  --series "$SERIES" --date "$CLOSED_DAY"
python -m src.evidence publish --project "$PROJECT" "$BUNDLE"
python -m src.evidence rebuild
```

第一条用于已完成且已导出摘要的模拟日账。补建指定历史修订时追加 `--revision 1`，需保留完整摘要链、原登记和冻结凭据。发布前会核对原始摘要、冻结输入、Catalog 读回、实收凭据和账本。新 OKX 序列可将 `okx.definition` 从交易所规则生成的 JSON 传给 `src.nautilus_daily.okx_daily --instrument`。一个序列固定一个定义。旧序列保留原冻结代码和规则，升级生产代码须用新序列。只有旧摘要且缺少实收凭据的复盘显示未关联。

第二条每次接收一份 JSON。行情用 `kind=catalog`，财报和新闻分别用 `fundamentals`、`news`，字段为 `instrument`、`series`、`rows`。修订另加 `previous` 和 `reason`。股票由发布者提供交易所时段、停牌和当时可用的复权依据。独立研究用 `kind=research`、`filed_reference`、`market`、`events` 和 `cutoff`，引用同一标的已发布的版本。完整字段见[股票样本](../../agent/tests/evidence_equity_sample.py)与[永续样本](../../agent/tests/evidence_acceptance.py)。第三条从本地发布凭据重建当前归档的索引，不联网取数或重跑策略。

### 时间和引用边界

- OKX 首次取得已确认的历史柱时沿用 P1 的收盘约定。若收盘后曾观察到未确认，保留拒收记录和该版首次确认的本地时间。未知时间标为缺口，迟到值可事后查看，不能交给原时点的策略。请一并备份序列私有目录的 `confirmations`。已发布旧证据可读。旧冻结文件若缺少可用时间依据，不能新建完整运行关联。
- 同一归档修订固定一组输入和一个截止时间。重复登记复用原凭据，变更请另建归档修订。反查只返回实际覆盖区间。一个快照中的缺口会把同一项引用分成多段。跨日补建先核验整个冻结运行，再按研究日收盘裁剪展示和引用。
- Vibe 和 v2 分别展示开盘及收盘时刻。Vela 核对图表实际可读的开盘时间与价量。每页实柱之间的缺失时段在图内留白，跨页和页外缺口可查区间提示。休市和停牌按交易日历处理。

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
PYTHONDONTWRITEBYTECODE=1 PYTEST_ADDOPTS="-p no:cacheprovider" PYTHONPATH="$NT:$NT/python:$PWD/agent" \
  "$VIBE_EVIDENCE_V2_PYTHON" -m pytest --noconftest -q agent/tests/test_nautilus_v2.py agent/tests/test_evidence_daily.py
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

本次模拟项目为 `prj_e718d7d9a6a4`，D+1 原版为 `note_600320e3c0c4_r1@bbf148a6fc0bc29a803f4f24e7ab73b29119c0ee669cd0c37eb6e9d5dd86b0ad`。研究日为 2026-01-03，摘要修订 1。股票项目为 `prj_0272c1407f02`，原版为 `note_a1a35b327ce9_r1@4ab8086529c2841572b5cdf27cc785159e3525fefe6608735e2db1e3b4a7d86e`。每次重建样本会产生新的项目、运行和随机合约。

| 反查项 | 核对结果 |
| --- | --- |
| 上游运行和路径 | `run-39a3aefb25fb43ed97bb07b3e5e3a0fb` · `BTCUSDT-50000-okx-default` |
| 冻结版本 | `f77de90ce77b052a7c2a2b8137d9686cfa966c803722cf824ee383861975d331` |
| 策略版本 | `b1ac26f7de2a2f0053a5510672989dd10c7b15bb66da1595d2c55420a612d6b2` |
| 输入 | 成交、标记价、90 天小时预热、资金费和盘口均反查到 D+1 归档修订 |
| 成交 | 事件 23 成交价 111.1，仓位从 0 到 443.2943，同分钟收盘 111.0 |

永续取 2026-01-02 00:00 至 01-04 00:00 UTC，顺序 BTC → ETH → 运行中登记的 TE9E382 → 返回 BTC。股票取 2025-01-02 20:57 至 01-03 14:32 UTC。浏览器阻断外部请求，逐页读取明细、v2 实收和 Vela 十字光标，分别与独立预期比对。

| 成交分钟线 | snapshot_id | Vibe | v2 | Vela | 差异 |
| --- | --- | ---: | ---: | ---: | ---: |
| BTC-USDT-SWAP.OKX | `8c9a0cf34b0f13168c3206ee00a82c4d9bca64c1ebe288c71d1506acc68ecaff` | 2880 | 2880 | 2880 | 0 |
| ETH-USDT-SWAP.OKX | `ecb9d6c9e6fb6a90c5fdff8d7db02e864e5a7f62c3d4df192f6354a1d48edf9c` | 2880 | 2880 | 2880 | 0 |
| TE9E382-USDT-SWAP.OKX | `92f339b5fe521c069ba3bcd7bf81d3e4d780d11692fc58525ee5319b6f40099c` | 2880 | 2880 | 2880 | 0 |
| SYNC.XNYS 前复权 | `9e747d3269af2351fb4234d287c5015c4fb9b41013086fdbb357544669059e56` | 4 | 4 | 4 | 0 |

D 日原版只见 1440 根。跨日窗口在 23:59:59、00:00、00:01 分别可见 1、2、3 根，前两根合计 0.17 BTC。返回原复盘后报告导出逐字节不变。实停 PostgreSQL 时原版导出成功，证据返回不可用。重启并从凭据重建后，完整查询结果与故障前相同。

### A01–A18 复验

三端联调使用 `824e4889`，随后在 `e9ed5f5b` 合并披露发布时重复的前版判断，并重跑后端回归。外部行情接口用离线样本替代。主流程经过真实 PostgreSQL、独立 v2 Catalog、回放引擎、项目 API、Chrome 和 Vela。故障注入、迟到响应及权限边界另用下列专项测试验证。

| 编号 | 结果 | 复验证据 |
| --- | --- | --- |
| A01 | 通过 | 从指定复盘打开证据，按快照反查原运行及修订，导出逐字节相同。 |
| A02 | 通过 | 跨零点三次回放为 1、2、3 根，D 日末两根合计 0.17 BTC。 |
| A03 | 通过 | 场所、标的和价格口径分别校验。5 张为 0.05 BTC，标记价无量，错误换算拒收。 |
| A04 | 通过 | 独立预期检出时间偏移、漏柱、重复、价格、精度和三端共同错误。另将 v2 收盘提前一分钟，后端及 Chrome 均报差异。 |
| A05 | 通过 | 股票四根逐项一致。独立 v2 另测零量、收市、停牌、漏柱及复权生效时间。 |
| A06 | 通过 | 收入按可用时间由 100 变为 120，原版不变。只有披露日期时按来源时区处理。 |
| A07 | 通过 | 初稿、更新、重复、延迟、截断和断源分别核验。断源后恢复也不能回写旧版本。 |
| A08 | 通过 | 原版收盘 100，更正 100.1 在更正前为缺口。反查剔除缺口、越界时段和其他项目。 |
| A09 | 通过 | 成交 23 点击后立即核对 Vela、明细及持仓。另测零成交日、跨日持仓、仅修订盘口及用连续运行补登较早研究日。 |
| A10 | 通过 | 缺柱、缺必要盘口、迟到确认及抽样覆盖均有缺口。Chrome 中缺十分钟的区域留白且无价量读数。 |
| A11 | 通过 | 乱序和并发重试复用版本，冲突绑定被拒。中断后可恢复，指定版本损坏时拒读。 |
| A12 | 通过 | 实停隔离 PostgreSQL 后导出成功，证据不可用。重启并从凭据重建后正反查与原结果相同。 |
| A13 | 通过 | 旧凭据可读，单有摘要时不推断运行。项目共享及撤权检查通过。 |
| A14 | 通过 | 真实账户、诊断运行、越界及私有字段被拒。只读流程未修改原任务或运行。 |
| A15 | 通过 | 一次切换到 ETH，三端逐项核对，返回 BTC 后恢复原版，导出不变。 |
| A16 | 通过 | 运行中登记上表随机合约，无需重启。另测小报价 0.00000010 与 0.00000011 无损发布。 |
| A17 | 通过 | 组件测试让甲、乙响应迟于丙，切回甲后再送达旧响应，均未覆盖当前选择。 |
| A18 | 通过 | 无运行、缺行情、口径不兼容及单端失败分别显示状态，可用数据保留。 |

入口见[跨端浏览器核对](../../frontend/test/evidence.mjs)、[复盘与切换](../../agent/tests/evidence_acceptance.py)、[日账和持仓](../../agent/tests/test_evidence_carry.py)、[修订与中断恢复](../../agent/tests/test_evidence_store.py)、[项目反查](../../agent/tests/test_evidence_api.py)及[图表交互](../../frontend/src/components/projects/__tests__/EvidenceBars.test.tsx)。
