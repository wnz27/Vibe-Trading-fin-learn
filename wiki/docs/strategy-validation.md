# P4 · 策略评审与一次性留出

从项目的[离线实验报告](offline-experiments.md)点击「发起验证」。先核对原报告修订、运行、假设、反证和两个合约的配对数。复现一致只能说明开发实验可重复。P3 保留原结论和 `unverified` 状态，开发段不计入新样本。

## 两次决定

1. 项目所有者填写最后一个开发或调参日及依据，包含库外查看和制定规则时用到的行情。选至少两个滚动窗和其后的一个留出窗。所有计分日必须晚于截止日。指定观察天数、涨跌阈值、环境覆盖、原版截断检查时刻和样本下限。逐项填写收益、超额、回撤、恢复、成本和稳健性要求。数值没有生产默认值。
2. 保存修订，核对 UTC 边界、冻结版本和计算口径，再点「确认标准并滚动验证」。BTC 和 ETH 采用同一套标准，分别判定。每份方案选放量倍数、实体占比或止盈比例中的一项，固定两侧邻近值。两条路径都用原版、低值、高值、费率、滑点、联合加压六种条件重新回放。每窗空仓启动，按标记价结算期末财富。各窗的收益不能接成一个连续账户。
3. 复核每窗、每种场景的分母和失败原因。原版收益及各场景的退化按各自预定的达标窗数判断，样本和风险逐窗核对。期末仍未恢复时，达到恢复时限判失败，未到时限判观察不足。恢复设为观察项时仅披露。两合约的共同日、相关性、共同亏损和敞口也只供观察。
4. 核对通过初筛的全部 A 路径、对应 B 基准、区间和指纹。名单不可增删。可保留待确认状态，或放弃本次计划。点击「锁定并启用最终留出」后，**整批登记即消耗该区间**，即使第一条回放尚未启动。只执行名单上的原版 A/B。换输入、改条件或换参数需新建修订、写明理由并重新批准，已使用区间不能再计分。
5. 在项目「策略评审」查看各版差异、登记、首次读取、逐笔证据和导出。由回撤峰谷定位 Vela，图上用开盘时刻标记刚收盘的分钟。输入快照编号可反查授权范围内的评审，包括更正版的前序版本。更正不会替换原凭据。

两次确认分别等待最多一小时。客户端超时后先刷新原运行。重复提交相同批准只查询已有进度。执行中断按证据不足处理，已登记的区间仍保留。若只在发布时中断，选择「恢复发布」会核对原输入、登记和每条路径的账本再发布，不能借此重新撮合。

## 准备和备份

沿用 [P2 证据库](research-evidence.md)、项目写权限及 P3 的独立 v2 环境。验证入口位于 Vibe 的 `agent/src/validations/v2_runner.py`，由配置的独立解释器加载已核对的 v2 源码与原生库。只支持 OKX USDT 本位 BTC、ETH 永续合约及已批准的 P3 模板。所有项目、服务实例须共用同一个证据库、PostgreSQL 索引和固定的 `NAUTILUS_PATH`。默认研究库为 `~/local_data/zk_n_data`。

数据管理员在封存库中导入两合约各自的成交分钟线、标记分钟线、90 天小时预热、历史盘口和资金费。用以下方式创建项目封存入口。

```python
from src.config.evidence import evidence_settings
from src.evidence.store import EvidenceStore
from src.validations.vault import Vault

vault = Vault(EvidenceStore(*evidence_settings()), project_id)
```

只向 `vault.store` 调用 `publish_market` 和 `publish_aux`，然后调用 `vault.seal([btc_trade_id, eth_trade_id], origin=来源说明)`。每窗 1 至 245 个完整 UTC 日。封存时绑定同规则、同范围的辅助数据，缺项或来源不明时停止。示例见[五类输入](../../agent/tests/validation_market.py)及[封存步骤](../../agent/tests/validation_acceptance.py)。

普通项目入口仅列出封存窗编号、起止时间和指纹。已发布的普通行情按已暴露处理，包括其他项目的同合约重叠数据和已撤权旧版。不能把研究库外的查看历史自动补入登记，需在首次确认前如实说明。旧版 `oos-*.lock` 按原运行凭据中的实际起止区间保守排除，凭据不全先查原记录。

同时备份项目和 P3 归档、证据库的对象及授权、`sealed/`、`validations/`，以及 `$NAUTILUS_PATH/runs/perp/` 下的登记、标记和旧凭据。保持原依赖锁、引擎、适配器、验证器源码。不要把这些目录作为静态资源发布。中断后单独换输出目录或恢复过时的登记副本会破坏核验。

## P5 只读资格

每次准入调用 `POST /api/projects/{project_id}/validations/{validation_id}/check`。请求提供评审的 `revision`、最终 `receipt`，以及待运行版本的 `instrument`、`path_id`、`source_hash`、`parameters_hash`、`assumptions_hash`。核对返回的 `allowed`、`status`、`reason` 和对应的 `report_revision`。客户端只在本次请求明确允许时放行。服务不可用、版本改变、证据缺失或状态不明均拒绝。历史报告和旧查询不能代替本次核验。

所有者可填写原因暂缓资格，复核原版成功后明确恢复，也可从有效或暂缓状态直接撤回。撤回不可恢复。评审笔记、导出、查询及报告重建不改变资格。资格只适用于该合约的精确 A 版本，不授权组合运行，不创建模拟账户，不改变日账和实盘权限。

## 断网复跑

预装 Vibe 依赖、独立 v2、PostgreSQL 工具、Node 25、Chrome 和 frontend 依赖。从仓库根目录在 Bash 中运行。使用全新临时目录和独立 Unix 套接字，确保本地端口 53945、17053 空闲。固定模型只选择合成观察。下列命令保留本次证据，退出时停止临时服务。

```bash
set -e
source .venv/bin/activate
umask 077
export WORK="$(mktemp -d)"
export NT="$(cd ../nautilus_trader-fin-learn-k7 && pwd)"
export VIBE_EVIDENCE_V2_ROOT="$NT" VIBE_EVIDENCE_V2_PYTHON="$NT/python/.venv/bin/python"
export VIBE_TRADING_HOME="$WORK/home" VIBE_NAUTILUS_ROOT="$WORK/public" NAUTILUS_PATH="$WORK/nautilus"
export VIBE_EVIDENCE_DSN="host=$WORK port=53948 dbname=postgres" PYTHONPATH="$PWD/agent"
export NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost
export VIBE_EVIDENCE_TEST_VALIDATION="$WORK/validation/validation.json"
initdb -A trust -D "$WORK/pg" --locale=C -E UTF8
pg_ctl -D "$WORK/pg" -l "$WORK/pg.log" -o "-k $WORK -p 53948 -h ''" start
API_PID=
WEB_PID=
cleanup() {
  if [ -n "${WEB_PID:-}" ]; then kill "$WEB_PID" || true; fi
  if [ -n "${API_PID:-}" ]; then kill "$API_PID" || true; fi
  pg_ctl -D "$WORK/pg" stop -m fast
}
trap cleanup EXIT
PYTHONDONTWRITEBYTECODE=1 PYTEST_ADDOPTS="-p no:cacheprovider" PYTHONPATH="$NT:$NT/python:$PWD/agent" \
  "$VIBE_EVIDENCE_V2_PYTHON" agent/tests/evidence_daily_sample.py "$WORK"
python agent/tests/evidence_acceptance.py "$WORK"
python agent/tests/experiment_acceptance.py "$WORK" prepare
python -m tests.validation_acceptance "$WORK" prepare
python agent/tests/experiment_acceptance.py "$WORK" serve > "$WORK/api.log" 2>&1 &
API_PID=$!
(cd frontend && VITE_API_URL=http://127.0.0.1:53945 exec node node_modules/vite/bin/vite.js --host 127.0.0.1 --port 17053 --strictPort) > "$WORK/web.log" 2>&1 &
WEB_PID=$!
url="$(python -c 'import json,sys; c=json.load(open(sys.argv[1])); print("http://127.0.0.1:17053/projects/"+c["project_id"]+"?note="+c["filed_reference"])' "$WORK/context.json")"
curl --retry 30 --retry-connrefused --retry-delay 1 -fsS http://127.0.0.1:17053/ -o /dev/null
curl --retry 30 --retry-connrefused --retry-delay 1 -fsS http://127.0.0.1:53945/sessions -o /dev/null
node frontend/test/experiments.mjs "$url" "$WORK/p3.json" > "$WORK/browser.json"
python agent/tests/experiment_acceptance.py "$WORK" verify
node frontend/test/validations.mjs "${url%\?*}" "$WORK/browser.json" "$WORK/p4.json" > "$WORK/p4-browser.json"
python -m tests.validation_audit "$WORK" > "$WORK/audit.json"
echo "$WORK/audit.json"
python -m pytest -q agent/tests/test_validation_{api,archive,engine,faults,metrics,registry}.py
PYTHONPATH="$PWD/agent:$NT:$NT/python" "$VIBE_EVIDENCE_V2_PYTHON" -B -m pytest \
  --noconftest -o addopts= -q agent/tests/test_validation_engine_v2.py
(cd frontend && npm run test:run -- src/components/projects/__tests__/Validations.test.tsx)
```

[浏览器流程](../../frontend/test/validations.mjs)从指定的原报告开始。[独立复算](../../agent/tests/validation_audit.py)直接核对五类快照、逐笔成交、费用、资金费、分钟财富、截断账本、两阶段登记以及 PostgreSQL 反查。每次复跑会生成新编号。`audit.json` 保留每条路径的凭据摘要和原版结果。私有原件在 `$WORK/home/evidence/validations/<项目>/<验证>/<运行>/<窗口>/<场景>/<路径>/`，包含 `receipt.json`、`events.jsonl`、`wealth.csv.gz`、`terminal.json` 和 `metrics.json`。

## 一次完整核对

本次使用隔离合成行情、Chrome、PostgreSQL 和 NautilusTrader v2 `2.0.0rc12`，上游提交 `e8c7502c91dce4c80da154f869522a24e27c28f8`，独立解释器为 Python 3.13.3。所选实验和重新回放的业务差异为 0。下面的阈值只为检验程序而设。

| 项目 | 核对值 |
| --- | --- |
| 项目与原报告 | `prj_0f15936cd4dd` · `note_cb78fef36292_r1` |
| P3 实验和运行 | `exp_c32397ad62c746dd` r2 · `run_ed48c6eba6984af79883842e16a8183d` |
| P4 验证与修订 | `val_c74b8a7e12644d9d` r2 |
| 评审指纹 | `ee133efedcb0867abb9548610e5519d1c374b5feebd2658770f43332d4979c2f` |
| 验证器指纹 | `d07808286be8093aa26e9e904bed39cae1ff67c8f6d8451867941436a4e9fdc8` |
| 锁定名单 | BTC、ETH 各自的 A 与 B · `66c30e944ee3e165ba273996f44462f141a86e1cfe08a12581ea025b2d2c905e` |
| 滚动运行 | `run_fbc05ceb88a49f7f37bcacb6c5213977` |
| 滚动回执 | `d2ba3afd634e1838fcd0b9cfc16e7d0969cabdca6f587e54978e6dde3ec72e63` |
| 最终运行 | `run_922c693567ada506b3837abff91ed174` |
| 最终回执 | `a4eaebe2456b69e7c62d344e7fc25d4bed0ba5bfc7221bf0fbfd7ec082b308f0` |
| 最终评审 | `p4_0e632181605399ff5fb28b849022943f61bfb04454b550cff777da36d262aa66` |

两次批准人均为本地项目所有者 `user`。以下为 2026-12-28 UTC 的实际操作时间，区别于表中的合成行情日。

| 阶段 | 批准 | 登记 | 启用顺序 | 计分路径 |
| --- | --- | --- | --- | ---: |
| 滚动 | 05:13:54.771385 | 05:13:55.148914 | 05:13:55.159453 → 05:15:20.516138 → 05:16:18.114884 | 72 |
| 留出 | 05:17:06.841111 | 05:17:06.889926 | 05:17:06.903921 | 4 |

每窗至少 2 组配对，A、B 各至少 2 笔平仓。A 净收益率不低于 0%，超额不低于 0.5 个百分点，原版滚动要求 2/3 窗达标。每窗观察前一日涨跌，阈值为 ±2%，第 303 分钟比对原版截断结果。放量倍数从 2 分别调至 1.8 和 2.2，Maker、Taker 费用各增加 1 个基点，主动滑点增加 2 个基点。每种变体的收益下降和回撤增加均不得超过 2 个百分点，要求 3/3 窗达标。A 回撤上限 0.4%，必须在 3 分钟内恢复。

| 行情日 UTC | 环境或阶段 | A 净收益率 | B 净收益率 | 超额（百分点） | A 最大回撤 |
| --- | --- | ---: | ---: | ---: | ---: |
| 2026-04-03 | 上涨 · 两合约 | 0.4166064% | -0.309576% | 0.7261824 | 0.0906470% |
| 2026-07-03 | 下跌 · 两合约 | 0.34916528% | -0.309576% | 0.65874128 | 0.0907080% |
| 2026-10-02 | 震荡 · 两合约 | 0.4166064% | -0.309576% | 0.7261824 | 0.0906470% |
| 2027-01-01 | 留出 · BTC | 0.4166064% | -0.309576% | 0.7261824 | 0.0906470% |
| 2027-01-01 | 留出 · ETH | 0.4166064% | -0.309576% | 0.7261824 | 0.5408316% |

逐条核对 76 份结束回执，每份 1,440 个分钟点，另有 12 份截断记录。表中回撤展示至小数点后七位，判定使用未舍入值。两合约初筛均通过。留出期 A 从 50,000 USDT 到 50,208.3032，B 到 49,845.212。BTC-A 保留。ETH-A 在 05:02 UTC 因回撤超过上限淘汰。Vela 选中 `2027-01-01 05:01:00Z` 开盘的成交柱，开高低收分别为 101、101、97.9、101，成交量 600。按精确版本查询仅 BTC-A 有效，ETH-A、BTC-B 和替换参数的 BTC-A 被拒。

各窗原版路径的 `receipt.json` 内容摘要如下。每份回执绑定批准输入、实际读入、场景、登记与逐笔文件摘要，其他场景可在本次 `audit.json` 的 `rolling.seals` 核对。

| 行情日 UTC | 路径 | 凭据摘要 |
| --- | --- | --- |
| 2026-04-03 | BTC-A | `229975756b9d098b73d5d70f6d2d1e9d6bbefb12fb0f1e211964bd6522b700ec` |
| 2026-04-03 | BTC-B | `2a5b89e57617084ce657c0eae865ee676104c3a1ced0e41f096e51b15ef16ff1` |
| 2026-04-03 | ETH-A | `95cedffc979401468fccfabae7c08b735b18289910ab998a4724397949948c9f` |
| 2026-04-03 | ETH-B | `b8379e3e7e0849b75fc2fc4cd9d61ce5be1159b4dccd002eb9714e890b36b281` |
| 2026-07-03 | BTC-A | `9de73fd2cf858bdc21ad9e17ea43ea316d3ac843dd80476cc9a4619422d58485` |
| 2026-07-03 | BTC-B | `028de99ef7f386842ba2b2a2d0b9c175056e58f1c6741901d82141089be002c1` |
| 2026-07-03 | ETH-A | `b5d4627a9072b31d6e8cdf64786acd63e7a634a85dba623a4aee50f672979c14` |
| 2026-07-03 | ETH-B | `01ce6980cb8046d9dd92d60226718ce42422159378a67e8334d36711b4b56700` |
| 2026-10-02 | BTC-A | `720a28a405ace7b4be6c43e23221a061dd6d7fcd70c7c79c02685cc802277742` |
| 2026-10-02 | BTC-B | `9ca41db4ba0866aa39c4ef0f05f0a4b4b794d2b517ca13f606efdc1cd973dcb0` |
| 2026-10-02 | ETH-A | `e8c954a51f048c9686c23e954efa4317b251862b5bc27a5a00856e6f22a90636` |
| 2026-10-02 | ETH-B | `adfc0b126198d76aaf039acfde324848028a37541b08e6b2838ffbd2c3a6d16b` |
| 2027-01-01 | BTC-A | `4606600e1fdd8aeb0745403a3b41b21859fd75631647e3eb7cdbe402465a981d` |
| 2027-01-01 | BTC-B | `01fee2f6792e05e28f6a3441e6de637d4518ac22dd06577d34e563488469e435` |
| 2027-01-01 | ETH-A | `9c2520f874dce6c45c8b6c49b100b8e07ec1b96075de339ecd0e116a4d768827` |
| 2027-01-01 | ETH-B | `960f7f16a9807f22500f7f34673f42222c4e9b08b9c1f49cb315ec988f86d4fb` |

## 三种结论的手算边界

这组指标测试独立于上面的浏览器行情。以 100 USDT 开始，基准期末 104，最大回撤上限 20%，恢复时限 3 分钟，其余必需条件均满足。

| A 的连续分钟财富 | 结论 | 依据 |
| --- | --- | --- |
| 100、110、88、99、110 | 保留 | 净收益 10%，超额 6 个百分点。回撤 20%，从前高到恢复 3 分钟，从谷底到恢复 2 分钟。 |
| 100、110、88、99、109.99 | 淘汰 | 满 3 分钟仍未恢复。 |
| 100、100、110、88、109.99 | 证据不足 | 结束时仅观察了 2 分钟。若末分钟缺失则另报证据缺口。 |

## A01–A23 验收记录

主流程走 Chrome、项目 API、PostgreSQL、Catalog 和独立 v2。其余分支分别使用[项目接口](../../agent/tests/test_validation_api.py)、[封存库](../../agent/tests/test_validation_archive.py)、[登记](../../agent/tests/test_validation_registry.py)、[故障注入](../../agent/tests/test_validation_faults.py)、[原生回放](../../agent/tests/test_validation_engine_v2.py)、[指标](../../agent/tests/test_validation_metrics.py)和[界面测试](../../frontend/src/components/projects/__tests__/Validations.test.tsx)。下表区分实际回放、合成账本及代码检查，不能据此推断生产行情表现。

| 项 | 核对方式和结果 |
| --- | --- |
| A01 | 浏览器从复现一致的 P3 报告发起。初筛两份合约通过，同一登记执行四条原版路径。只允许 BTC-A。 |
| A02 | 原归档每合约仅一组配对，初始草案无资格。错误报告修订及损坏的 ETH-A 账本均被拒。另核对 P3 复现差异判断和发起前的差异拦截。 |
| A03 | 接口拒绝模型代签字段、数字代替确认和过期修订。缺少费率单位对应的数值时定位到 `maker_bps`。登记后改费率产生新草案，不能沿用已用窗口及旧批准。 |
| A04 | 封存时拒绝空来源。其他项目已发布又撤权的相同区间仍冲突。更正版沿授权链反查旧报告，撤权后不能再借更正版查询。 |
| A05 | 浏览器在两次批准前均无相应结果。普通目录按编号查不到封存快照，P3 选样和未发布的 Vela 请求被拒。核对访问记录及导出对象。通用回测、模型和检索通过目录隔离与入口检查核对，未逐个启动外部服务。 |
| A06 | 原生回放覆盖预热脉冲、迟到的资金费、未到达盘口和截点后报价更改。单独移除截断回放的盘口后报告第一处差异。主流程逐项比较 12 条前缀的业务事件、财富及停机前状态。 |
| A07 | 核对午夜结算、持仓及未决退出、独立窗口重置、计分窗首尾相接。缺一个必需环境时该合约为证据不足。 |
| A08 | 较优邻近值不替换原版。高值无配对时样本不足，确实超过退化上限时淘汰。 |
| A09 | 三种压力均重新撮合。小本金下主动买价从 101 变至 101.1，后续委托因保证金不足跳过。以原账复算成交费用及资金费。 |
| A10 | 合成账本中保留失败窗，收益条件为 2/3。下降 2 个百分点达标，2.01 个百分点失败。单窗样本不足不能用另两窗抵消。 |
| A11 | 从期初下跌、重复前高、同深谷底、恢复恰好到期、观察不足及分钟缺失分别核对。最深与恢复最慢可属不同回撤。 |
| A12 | 两组合成日收益的 Pearson 系数为 +1，共同亏损 1 天。单候选、缺日、常数分别给原因。双方空仓时权重不适用。 |
| A13 | 两窗真实回放分别触发全淘汰和主动放弃。篡改名单返回 409。三者均无正式登记或留出读取。 |
| A14 | 跨项目并发、重复请求和重建服务后保持原登记。丢失登记后首次项目写入时，能找回同一运行。旧锁缺少凭据时停止。 |
| A15 | 首条正式路径写账后丢失响应，留出已使用，全批无资格。另在对账后中断发布，只恢复原编号和原登记对应的报告。 |
| A16 | Vela 定位 ETH 谷底，核对同版同刻成交柱。按成交快照反查并导出报告。事实、规则及回放可在无解释模型时读取。 |
| A17 | 基准 B、落选 ETH、换参数、跨项目及错误回执均拒绝。留出成交快照撤权后原版也被拒，评审回执撤权后该报告不再可查。笔记与重建不能恢复资格。 |
| A18 | 比较日账私有目录、暂停任务及原复盘摘要，核对浏览器请求和登记不变。测试库独立，未连接生产库、交易所或外部模型。 |
| A19 | 五月开发、六月三十日调参截止，四月及截止日当天被拒，七月一日起通过时间检查。并发预检后若同项目已登记更晚区间，过期草案不得占用此前日期。 |
| A20 | 提交后全部拒绝仍计一组，零平仓，成交率及完成率为零，单位手续费无样本。未提交时三项均无样本，缺委托记录标缺口。 |
| A21 | 两个 120 天区间重叠 119 天、只重叠一天和滚动与留出冲突均只有一批成功。相接可分批登记，预热需先获得早窗启用记录。 |
| A22 | 正式登记后首次读取前及首条路径执行中，各发一次替换请求。均返回 409。重建应用和客户端核验原名单、一次登记和一次启用。 |
| A23 | 暂缓后拒绝。移走账本时恢复失败，放回后须明确恢复。分别从有效及暂缓撤回后均不可恢复。最新资格文件不可读时拒绝。 |
