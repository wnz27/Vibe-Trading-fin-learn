# 用本机 Nautilus v2 生成 BTC 永续日账本

`btc-okx-daily` 独立读取 [OKX 公共行情](https://www.okx.com/docs-v5/en/)，不需要交易账户或交易所密钥。它与原有 `btc-daily` 分开登记和归档。Vibe 的 Python 环境不需要安装 v2。

## 研究口径

- 使用 `BTC-USDT-SWAP`，按 BTC 计量，UTC 日界。首日向前取 90 天已收盘小时线作为预热，此后每天取 1,440 根成交分钟线、1,440 根标记价分钟线和实际结算费率。只有需要入场时才要求该小时的真实买一卖一，缺失时回放失败。
- 路径为 `BTCUSDT-50000-okx-default`。使用本地 `perp_tranche` 的默认 `Settings()`、五份本金、模拟费率和保证金规则。初始财富 50,000 USDT。研究结果不能用于推断交易所实际成交、手续费等级或持仓。
- 每天从固定起点恢复连续模拟，逐行核对前一天的事件和分钟财富，检查输入哈希与同版校验凭据。该流程不执行固定历史窗口的参数校准或样本外实验，不使用诊断盘口。
- 请保留同版源码、原始校验、私有快照与回执。更换策略、合约规则或行情适配代码时重新校验并新建序列。连续回放的耗时与累计天数有关，留意日结窗口和磁盘空间。

## 手动复盘

在「自动化」找到 `Nautilus · btc-okx-daily`，保持该任务暂停，点 **手动复盘上一日（UTC）**。无需选日期。按钮按服务器 UTC 时间取最近结束的研究日。即使已有完整日结，每次点击也会检查本序列从起点至今缺失的盘口。页面列出本次修订日期，点日期可打开复盘，历史版本可从 Reports 导出。**补报**仅按所选日期读取已发布摘要。

此操作不会恢复定时器。没有整点采集也能运行。已有的实时盘口优先，缺失的小时从 [OKX 官方历史盘口](https://www.okx.com/historical-data) 的 BTC-USDT-SWAP 5000 档日包补齐。只接受整点后首分钟的真实买一卖一。快照恰好落在整点时，先应用紧接着的第一条秒级增量，不能直接拿整点快照成交。

研究日使用当天 01 至 23 点及次日 00 点的报价。最后一个点属于次日日包。[OKX 文档](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-historical-market-data) 说明盘口通常在 T+3 提供，实际以文件可用时间为准。当天没有入场信号时，缺少未发布的报价仍可日结。若信号所需的盘口尚未发布，程序会在冻结输入和启动引擎前停止，待发布后再点即可。不会用现价、成交价或估算价代替。

整日压缩包可能有数百 MiB，按分段校验下载。私有目录 `quotes/YYYY-MM-DD.json` 只缓存日包中提取的报价。缺失的日包或小时会在下次点击时重查。只需次日零点时，读完开盘快照及必要增量即停止。

### 迟到盘口和修订

- 只填空缺。已冻结的报价、K 线、资金费率及原始账本保持不变。没有新增报价时复用已登记的账本和复盘。
- 有新报价时，从最早受影响的研究日起重算后续连续账本，核验通过后按日发布修订。项目笔记保留前版链接和修订原因。新日结仍缺关键盘口时，已经完成的历史修订可以先归档。此前手动日结失败的日期，跨日后也会重试。
- 模型 API Key 在 Vibe 的「设置 → 连接」（`/settings#model`）中配置。选择供应商、模型，填入 API Key，兼容服务按需填写 Base URL，保存。公开盘口和本地规则不需要密钥。自动修订不重复调用模型。每日一次模型和本地规则任务使用本地解释，其他任务保留事实版。
- 私有登记目录下的 `<序列名>/current.json` 指向已完成的新版本，旧版仍可核验。发布或归档中断后再次点击可继续。已启动引擎但未成功登记时，按[中断与恢复](nautilus-upstream.md#中断与恢复)检查原始日志。

## 初次运行

在 Vibe 仓库根目录设置路径。以下示例使用同级的 Nautilus 仓库及其 `feature/zk_trading` 工作区。两仓各自核对分支。上游需包含 `examples/backtest/perp_tranche` 和已构建的 v2 Python 环境。

```bash
VIBE="$PWD"
NT="$(cd ../nautilus_trader-fin-learn-k7 && pwd)"
V2_PY="$NT/python/.venv/bin/python"
PUB="$HOME/nautilus-published"
REG="$HOME/nautilus-daily-state"
SERIES=btc-okx-daily
FIRST=2026-12-24
git branch --show-current
git -C "$NT" branch --show-current
umask 077
mkdir -p "$PUB" "$REG"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$VIBE/agent:$NT:$NT/python"
(cd "$NT" && "$V2_PY" -m examples.backtest.perp_tranche verify --runs "$REG")
```

将本次通过校验的 `validation.json` 绝对路径赋给 `VALIDATION`。首次运行前选定首个完整 UTC 研究日 `FIRST`，以后保持不变。历史日需要入场但没有当时盘口时不能补造。

**有并行开发时请固定运行副本。** 同一 Git 提交下的未提交改动也会改变策略版本。把通过校验的策略目录、测试、依赖锁、已构建的 v2 Python 包和本仓的 `agent/src/nautilus_daily` 放在发布区之外的独立副本中，保留 Nautilus 的 Git 版本信息。生产和导出任务的工作目录及 `PYTHONPATH` 都指向该副本。可复用原来的 v2 解释器，需保持虚拟环境可用。切换前用该副本再次运行 `verify`，核对原始凭据的 `engine`、`sources` 和 `lock`，并核对已登记运行的 `freeze.json` 中的 `assumptions`。保留原始校验文件供后续登记复核。

### 仅手动运行

新序列先运行一次，登记首日并发布绑定。已有绑定跳过此步。

```bash
"$V2_PY" -m src.nautilus_daily.okx_daily --root "$PUB" --registry "$REG" \
  --series "$SERIES" --first "$FIRST" --validation "$VALIDATION" --through "$FIRST"
```

在发布目录之外准备仅所有者可写、可执行的本机脚本。给 Vibe 服务设置 `VIBE_NAUTILUS_OKX_RUNNER` 为脚本绝对路径，重载服务。脚本接收序列名和 UTC 日期，其他路径、校验凭据、起点和解释器由本机固定。子进程仅继承基本的 `PATH`、`HOME`，下面的示例需要先将路径变量替换为本机绝对路径。

```sh
#!/bin/sh
set -eu
umask 077
test "$1" = btc-okx-daily
cd "$NT"
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 PYTHONPATH="$VIBE/agent:$NT:$NT/python"
exec "$V2_PY" -m src.nautilus_daily.okx_daily --root "$PUB" --registry "$REG" \
  --series "$1" --first "$FIRST" --validation "$VALIDATION" --through "$2"
```

保持 Vibe 中的该序列暂停，不安装生产和导出计划。其他来源、等待绑定和诊断任务不显示此按钮。

### 可选的定时方式

```bash
"$V2_PY" -m src.nautilus_daily.okx_daily --root "$PUB" --registry "$REG" \
  --series "$SERIES" --first "$FIRST" --validation "$VALIDATION"
"$V2_PY" -m src.nautilus_daily.dispatch --root "$PUB" --registry "$REG" \
  --series "$SERIES" --enable
```

需要自动日更时，才将不带 `--through` 的生产和导出命令交给本机计划任务。仅使用历史盘口时，可在 UTC 00:05 至 00:45 每五分钟唤醒生产命令，导出器在 00:10 至 00:45 查验登记。需要实时盘口时可额外在每小时第 0 分钟唤醒生产命令。调度器中使用展开后的绝对路径、相同的环境变量和私有权限。已登记的日期不重复运行。连续模拟依赖前日通过的登记，不能跳过失败日。

## 项目、模型和补报

按[日更说明](nautilus-daily.md#配置日更)配置 Vibe 的发布目录和调度器。在项目中预览并确认新序列。仅手动运行时暂停该序列。开启自动日更后每天 UTC 00:15 首次读取，最晚 00:46 复查。macOS 须保持用户登录，机器休眠可能错过盘口和日结窗口。

- 默认仅事实。选择本地规则后，只显示有字段支持的解释和复查项，不调用模型。
- 若授权「每个新研究日最多调用一次」，在 Vibe 设置的「连接」区保存供应商、API 密钥、模型和适用的 Base URL。手动复盘上一日和定时复盘共享该日额度。首次符合条件的日结锁定已保存的模型和端点。无有效配置、连接已变更、补报或跨日迟到时不发起新的付费解释。会话失败保留事实版，不自动重发。模型只收到脱敏字段与可选解释，永远看不到原始账本。
- 再次预览并确认同一序列，可在每日限次与本地规则或仅事实间切换，保留调度时间和历史。停用时在 Vibe 暂停该序列，并停止对应的生产和导出任务，保留登记、发布区和历史报告。

启用前已完成的日期需显式补报。先按日期导出，再在 Vibe 的 Automations 选择同一研究日补报。核对摘要的 `status=complete`、分钟数和差额，点开任务历史的项目原版，确认 Reports 下载的是同一修订。历史补报可验收链路，正式日更还须观察一次真实日结自动归档。

```bash
"$V2_PY" -m src.nautilus_daily backfill --root "$PUB" --registry "$REG" \
  --series "$SERIES" --date "$FIRST"
```
