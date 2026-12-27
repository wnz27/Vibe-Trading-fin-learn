# P3 · 项目离线对照实验

在项目中打开「离线实验」，或从某版归档复盘的「查看数据依据」切到 ETH 后起草。首个问题是同一批短线信号下，三档只挂单能否在不降低目标数量完成率的前提下，减少每万元入场手续费。每个合约单独作答。

1. 核对支持材料、反例和缺口。打开笔记引用可核实当时的修订。新闻修订、笔记与历史实验只用于研究解释。可选的本机 Ollama 仅能选择已有记录，模型不可用时保留事实。
2. 补选 BTC、ETH 的同区间成交快照，逐一检查标记价、90 天小时预热、资金费和盘口版本。修改需要填写原因。检查 A、B 规则、资金、撮合条件、参数和失效条件，再点「确认并离线回测」。批准范围只有本次开发区间。缺少关键证据时，受影响的合约保留缺口。
3. 先核对整段财富，再看同信号入场。点击分子、分母或费用查看明细。异常可跳到两组首次差异，逐事件前进并保存复核笔记。导出的 Markdown 绑定报告修订。报告初始状态为 `unverified`。
4. 中断后先查看原运行。重试确认或恢复归档只找回该次结果。选择「按原版本复现」才会启动新运行。原版不可用时停止，采用更正数据需要建立新修订并重新批准。

## 运行条件

- 沿用 [P2 证据库设置](research-evidence.md)。Vibe 使用 PostgreSQL 及项目授权，独立进程使用含 `examples.backtest.perp_tranche` 的 NautilusTrader v2。保留同一份 v2 源码、依赖锁、原生库和 Vibe 适配器。备份项目、证据对象和授权文件，以及 `evidence/experiments` 下的批准、源码、参数、回执及私有账本。不要把私有目录作为静态资源发布。
- 仅支持 OKX USDT 本位 BTC 和 ETH 永续。开发区间为 UTC 整日，最长 245 天。每条路径独立建账。A 穿价才模拟成交。B 在到达后的首根完整分钟线收盘撮合一次，同一订单可有多笔成交，余量立即取消。样例按可成交量的 40% 向下取整构造第一笔同价流动性，剩余量为第二笔。入场可用量默认占该分钟成交量的 5%。这些假设无法证明真实排队次序和市场深度。
- 确认和复现串行跑四条路径，每条子进程限时 900 秒。这两项浏览器请求单独等待最多一小时，普通请求沿用 `VITE_API_TIMEOUT_MS`。关闭浏览器不会撤回已批准的运行。旧版本对应的报告仍可在项目历史中读取。
- 实验不读取最终留出集，不登记正式样本外运行，不发出 Paper 或实盘指令。合成数据的结论仅用于核对实现。

## 复跑隔离验收

准备已安装项目依赖的 Vibe 环境、独立 v2 环境、PostgreSQL 工具、Node 25、Chrome 和已安装依赖的 frontend。下列命令从仓库根目录在同一 Bash 会话执行。使用全新临时目录和本地 Unix 套接字，避免连接日常实例。外部网络可断开。测试端关闭调度器，固定模型选择两条合成观察，Playwright 阻断非本地页面来源。

```bash
set -e
source .venv/bin/activate
umask 077
export WORK="$(mktemp -d)"
export NT="$(cd ../nautilus_trader-fin-learn-k7 && pwd)"
export VIBE_EVIDENCE_V2_ROOT="$NT" VIBE_EVIDENCE_V2_PYTHON="$NT/python/.venv/bin/python"
export VIBE_TRADING_HOME="$WORK/home" VIBE_NAUTILUS_ROOT="$WORK/public" PYTHONPATH="$PWD/agent"
export VIBE_EVIDENCE_DSN="host=$WORK port=53948 dbname=postgres"
initdb -A trust -D "$WORK/pg" --locale=C -E UTF8
pg_ctl -D "$WORK/pg" -l "$WORK/pg.log" -o "-k $WORK -p 53948 -h ''" start
PYTHONDONTWRITEBYTECODE=1 PYTEST_ADDOPTS="-p no:cacheprovider" PYTHONPATH="$NT:$NT/python:$PWD/agent" \
  "$VIBE_EVIDENCE_V2_PYTHON" agent/tests/evidence_daily_sample.py "$WORK"
export VIBE_EVIDENCE_TEST_VALIDATION="$WORK/validation/validation.json"
python agent/tests/evidence_acceptance.py "$WORK"
python agent/tests/experiment_acceptance.py "$WORK" prepare
python agent/tests/experiment_acceptance.py "$WORK" serve > "$WORK/api.log" 2>&1 &
API_PID=$!
(cd frontend && VITE_API_URL=http://127.0.0.1:53945 exec node node_modules/vite/bin/vite.js --host 127.0.0.1 --port 17053 --strictPort) > "$WORK/web.log" 2>&1 &
WEB_PID=$!
url="$(python -c 'import json,sys; c=json.load(open(sys.argv[1])); print("http://127.0.0.1:17053/projects/"+c["project_id"]+"?note="+c["filed_reference"])' "$WORK/context.json")"
curl --retry 30 --retry-connrefused --retry-delay 1 -fsS http://127.0.0.1:17053/ -o /dev/null
curl --retry 30 --retry-connrefused --retry-delay 1 -fsS http://127.0.0.1:53945/sessions -o /dev/null
node frontend/test/experiments.mjs "$url" "$WORK/p3.json" > "$WORK/browser.json"
python agent/tests/experiment_acceptance.py "$WORK" verify
node frontend/test/experiment-replay.mjs "$url" "$WORK/browser.json"
kill "$WEB_PID" "$API_PID"
python -m pytest -q agent/tests/test_experiment_{api,research,metrics,replay}.py
PYTHONPATH="$PWD/agent:$NT:$NT/python" "$VIBE_EVIDENCE_V2_PYTHON" -B -m pytest \
  --noconftest -o addopts= -q agent/tests/test_experiment_engine.py
(cd frontend && npm run test:run -- src/components/projects/__tests__/Experiments.test.tsx)
pg_ctl -D "$WORK/pg" stop -m fast
```

[浏览器脚本](../../frontend/test/experiments.mjs)检查实际选中柱与报告导出。[归档核对脚本](../../agent/tests/experiment_acceptance.py)直接读取两次原账本、逐分钟财富和文件校验值，并核对 PostgreSQL 反查、复盘原文、暂停任务与 P1 私有目录摘要。合成行情由[独立样例](../../agent/tests/experiment_market.py)构造，每次运行都会生成新的项目和批准编号。

## 一次完整的离线核对

独立 v2 为 `2.0.0rc12`，Python 为 `3.13.3`，上游提交为 `e8c7502c91dce4c80da154f869522a24e27c28f8`。原复盘窗口为 2026-01-02 至 01-04 UTC，所选 ETH 快照只覆盖 01-02。批准时两个合约都使用 01-02 这一个 UTC 日。样例采用相同的价格轨迹和不同的合约面值，数量均已换算为各自的基础资产。

| 记录 | 本次值 |
| --- | --- |
| 项目与实验 | `prj_a289364aa52f` · `exp_80b94712d02547e1` |
| 原复盘 | `note_a1046c61ea72_r1@b9773a4fc8bf954b734b891a5dac5c9aa6fc7f9a0adff735b61d88b9ebfbe7c0` |
| 批准方案 | `note_089d94c30009_r2` · 补选相同开发区间的 BTC |
| 冻结版本 | `773d1a629da12f7d5bfe03681f4f5468ead6c45df7d7773decc33e6f04b72999` |
| 策略源码 SHA-256 | `0960f39a4efaf2408fbf82bac944f2b99704ad43ad6ada7aeae8e52e3cc5d97b` |
| BTC 成交快照 | `0ff4e7f29f5c6619c630db3e4cd0d81a58be35194026e8935f85c134d0d63c65` |
| ETH 成交快照 | `39fb4633123d225bef19d7bd7a336b1f044221c3a6afaca773c8d7d2b8bb1c92` |
| 原运行与报告 | `run_d58fb34741764f64bd97d75e3ce6a745` · `note_ed7c12184720_r1` |
| 复现与报告 | `run_afdecbd65236497bbc70be346a70b7ea` · `note_409204e5f75c_r1` |
| 异常复核 | `BTC-A #32` · 07:00:00.700 UTC · 原生账本 `OrderCanceled` · 笔记 `note_ea8674835b68_r1` |

| 路径 | 候选 / 入样 / 排除 | 有成交委托 / 提交 | 成交笔数 | 实际量 / 计划量 | 入场费 | 每万元入场费 | 净资金费 | 财富变动 | 对账差额 |
| --- | --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| BTC-A | 1 / 1 / 0 | 2 / 3 | 3 | 16 / 30 | 0.22316 | 1.4 | −0.16 | +5.61684 | 0 |
| BTC-B | 1 / 1 / 0 | 1 / 1 | 2 | 30 / 30 | 1.212 | 4 | −0.30 | −31.512 | 0 |
| ETH-A | 1 / 1 / 0 | 2 / 3 | 3 | 16 / 30 | 0.22316 | 1.4 | −0.16 | +5.61684 | 0 |
| ETH-B | 1 / 1 / 0 | 1 / 1 | 2 | 30 / 30 | 1.212 | 4 | −0.30 | −31.512 | 0 |

金额均为 USDT。两份合约各有一组配对，结论均为**本批样本不支持**。A 的每万元入场费少 2.6，但少成交 14 个单位，完成率低约 46.67 个百分点。A 第二档成交 6 后撤 4，第三档撤 10。B 的一笔委托收到两笔成交，委托延迟 200 毫秒，随后等待 119,300 毫秒到收盘。两次运行各四条路径，每条核对 1,440 个分钟点。复现业务差异数 **0**。

## A01–A16 记录

主流程使用本地 Chrome、Vela、真实项目服务、PostgreSQL、Catalog 和独立 v2。边界场景另用专项测试，表中分别标明核对方式。模型使用固定选择，未调用真实推理服务。

| 编号 | 核对结果 | 验证方式 |
| --- | --- | --- |
| A01 | 两次运行均完成四条路径。原复盘、暂停任务和 P1 私有文件摘要不变。 | Chrome 与原账本核对 |
| A02 | 由 ETH 起草后补 BTC，关闭面板回到 ETH。直接提问可另建假设。 | Chrome、项目 API |
| A03 | 正反记录分列，笔记按修订和指纹打开。更正保留可用时间，缺来源、无反例和无效模型回复分别处理。 | 研究、API、组件 |
| A04 | 放弃、冒充模型确认、数字代替布尔值及过期批准均受阻。并发确认恢复同一运行，改费率后重新审批。 | 项目 API |
| A05 | 修改阈值改变触发结果。篡改代码或冻结参数时拒绝执行。 | v2、项目 API |
| A06 | 首笔委托 05:00:00.500 提交，05:00:00.700 到达。已发生的触价无效。另验整点和 05:01:01 报价、迟到费率与截断前缀。 | v2、Chrome |
| A07 | ETH 只有成交线时列出其余四类缺口，BTC 两侧可查，整体为不完整。信号缺盘口时记录时刻。 | 项目 API、v2 |
| A08 | 逐笔价量、入场费、资金费和期末财富与上表一致。全成样例支持，正常 B 吃单无误报。 | 原账本、v2、指标 |
| A09 | 降档、单侧占用、资金不足、拒单和期末未决各自留痕。拒单保留在提交分母。 | v2、指标 |
| A10 | 无提交显示无样本，已提交零成交显示 0%。未平仓跨结算点按实际仓位结算。 | v2、指标、组件 |
| A11 | 多空跨日、内部划转、退出费用对平，重复扣费和错误分钟财富被拒。 | 十进制账本测试 |
| A12 | 真实浏览器定位第二档撤余，B、A 成交分别落在 05:01、05:02 开盘柱。另用只读 Chrome 注入意外吃单和零成交事件，分别核对角色、跳过原因和蜡烛。组件补验同毫秒逐笔。 | Chrome、组件 |
| A13 | 从快照反查两次报告，切回原版导出字节一致。迟到请求不覆盖新选择。重复通知不多计成交。 | PostgreSQL、Chrome、组件 |
| A14 | 换运行编号复现，业务差异 0。保持财富不变，改变成交时间、委托关联、待撤状态或风险停止标志可定位差异。 | 原账本、复现测试 |
| A15 | 分别中断报告后的发布和回执后的本地保存，恢复沿用原运行和修订。模型不可用仍有事实表。 | 项目 API、研究 |
| A16 | 跨项目修订、撤权快照、只读写入、私有字段和任意脚本均被拒。输入不支持的合约或档数只能保留草案。 | 项目 API、指标 |

[回放边界脚本](../../frontend/test/experiment-replay.mjs)在主流程验收后独立执行。它只读原始成交线，向 Vela 组件提供内存中的故障事件，不写入项目或回测结果。

专项入口包括[项目审批与恢复](../../agent/tests/test_experiment_api.py)、[证据选择](../../agent/tests/test_experiment_research.py)、[独立引擎](../../agent/tests/test_experiment_engine.py)、[指标与对账](../../agent/tests/test_experiment_metrics.py)、[原始生命周期](../../agent/tests/test_experiment_replay.py)和[项目交互](../../frontend/src/components/projects/__tests__/Experiments.test.tsx)。
