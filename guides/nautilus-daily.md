# NautilusTrader 每日研究复盘

适用于本地 Linux 或 macOS 上的 v2 `perp_tranche` 研究产物。Vibe 按 UTC 日归档中文报告，保留待核实状态。每个项目和研究序列每天一份笔记，补报或更正追加修订。报告仅作模拟研究。

没有现成上游日账本时，可[使用本地 Nautilus v2 和 OKX 公共行情](nautilus-okx-daily.md)建立独立模拟序列。

## 先用历史诊断试跑

1. 在 Nautilus 主机准备独立发布目录。用 v2 环境的 Python 3.11+ 运行本仓的独立导出器，只用标准库。以下命令从本仓根目录执行，`RUN` 指向已完成且保留原始目录名的 `run-<id>`。勿把原始运行、登记或密钥放到发布区。
2. 在 Vibe 中新建隔离的历史演练项目。仅将发布目录只读挂载给 Vibe，例如挂载为 `/mnt/nautilus-published`。同机可用单独的只读用户。给 Vibe 服务设置 `VIBE_NAUTILUS_ROOT` 为该目录的绝对路径并重启。无需给 Agent 增加文件权限，也无需改变 Vibe 自带的 NautilusTrader 1.231.0。

```bash
export PUB="$HOME/nautilus-published"
export REG="$HOME/nautilus-daily-state"
export PYTHONPATH="$PWD/agent"
# RUN 由操作人指定，指向包含下列日期的历史诊断目录
python -m src.nautilus_daily bind --root "$PUB" --series btc-lab \
  --source perp --run "$RUN" --path BTCUSDT-50000-adaptive
for day in 2025-04-08 2025-04-09 2025-04-10; do
  python -m src.nautilus_daily backfill --root "$PUB" --series btc-lab \
    --run "$RUN" --date "$day"
done
```

3. 从 **Projects → Schedule review** 进入自动化，确认项目，在项目选择框下展开 **NautilusTrader 每日复盘**，填入 `btc-lab`，点 **预览绑定**。核对标的、本金、路径、策略版本、来源、用途、日界和项目。诊断绑定只允许指定日期手动补报。删除任务后仍会检查项目中的已有笔记，历史诊断与日常模拟须使用不同项目。
4. 默认只生成事实版。要自动解释，请勾选授权并核对预览显示的模型。支持已配置的 OpenAI 兼容、Anthropic 和 DeepSeek 对话模型。请求可能计费。模型只接收核验后的汇总数字和可选解释，不能调用工具。更换模型或端点、撤销授权时，在原项目填写同一序列，重新选择解释方式、预览并点击 **确认绑定**。任务保留原计划、暂停状态和运行记录。配置已变化时，旧预览会失效。
5. 在新任务中依次选择三个 UTC 研究日，点 **补报**。从 **Run history → Filed review** 打开原版，或在 **Reports → Filed review → Full Report** 导出 Markdown。示例三日净变动应为 2359.33331749、2781.40939485、0 USDT。第一天的浮盈已计入当日总财富。诊断中的模拟盘口无法证实真实成交价格。早期历史诊断没有原始产物哈希，报告会标明这一限制。

## 正式来源尚未接入

可以先开启 Vibe 的接收任务。设置 `VIBE_NAUTILUS_ROOT` 为已有发布目录，启用定时研究。在正式项目的 **Schedule review → NautilusTrader 每日复盘** 中填写预期序列名，勾选**未绑定正式来源时仅记录缺口**。核对项目、研究日和下次计划时间，再确认。仅在缺少序列描述时可用。无法读取、损坏或已存在的描述不能用等待模式绕过校验。

任务每天 00:15 UTC 开始检查，00:46 UTC 仍未接入就归档待核实的缺口。报告注明缺失区间、最后检查时刻和补报办法，不填造指标，不调用模型。可用原日补报检查最近一个已结束的 UTC 日。等待状态不会自动信任后续出现的文件。

正式来源接入后，在同一项目填入原序列，取消等待选项，再预览并核对来源和版本。保持模型授权未勾选即可仅用本地事实和规则。确认后原任务保留暂停状态、计划和运行记录，无需删除重建。选择原日补报时，正式数据追加到原缺口笔记，旧版仍可查阅。

## 配置日更

前提是上游能每天产出覆盖完整研究日的正式模拟账本。历史固定窗口只能演练。先以同一来源、同一策略已通过校验的正式运行作为绑定样本。日常任务使用独立序列与项目。新运行可以更换运行 ID。改标的、本金、路径、策略代码、冻结参数或规则时使用新序列。

已有每日生产命令时，可使用[上游退出登记](nautilus-upstream.md)完成首次绑定和逐日登记，再用[本机 UTC 调度](nautilus-dispatch.md)自动导出。接入后直接跳到本节的 Vibe 服务配置。下面的手动绑定、退出钩子和外部调度适用于自行管理计划时点的环境。请勿重复配置。

```bash
python -m src.nautilus_daily bind --root "$PUB" --series btc-daily \
  --source perp --run "$FORMAL_RUN" --path BTCUSDT-50000-adaptive
```

在上游研究任务的退出钩子执行登记。用任务原计划固定的研究日 `DAY`，实际退出码 `EXIT_CODE`，本次输出 `RUN`，原始校验文件 `VALIDATION`。只在进程退出后登记。正式运行的 `run.json.artifacts` 须含所选路径的事件、分钟账本、审计指标和终态快照哈希。登记与导出均核对这些原始哈希。登记不会发起研究或消耗样本外次数。

```bash
python -m src.nautilus_daily register --root "$PUB" --registry "$REG" \
  --series btc-daily --source perp --date "$DAY" --run "$RUN" \
  --validation "$VALIDATION" --exit-code "$EXIT_CODE"
```

登记会固定原始校验文件的哈希。若旧版正式登记缺少 `validation_hash`，请保留旧登记，核对原校验文件与进程退出记录后，在新的私有 `REG` 目录重新登记需要导出的日期，并同步更新登记和导出任务的目录。已经发布的摘要和历史笔记无需改写。

将以下命令交给本机调度器，按 UTC 每天 00:10 至 00:45 每 5 分钟执行一次，即 cron 表达式 `10,15,20,25,30,35,40,45 0 * * *`。调度器需提供带时区的计划时间 `PLANNED`，例如 `2025-04-09T00:10:00+00:00` 对应研究日 4 月 8 日。延迟执行仍传原计划时间。定时环境要配置 v2 Python、上述绝对路径和 `PYTHONPATH`。

```bash
python -m src.nautilus_daily daily --root "$PUB" --registry "$REG" \
  --series btc-daily --planned "$PLANNED"
```

启动 Vibe 服务并启用定时研究（`VIBE_TRADING_ENABLE_SCHEDULER=1`）。在日常项目中预览 `btc-daily`，核对来源、下一次执行时间和目标日后确认。默认仅用本地事实，模型解释需要单独授权。每天 00:15 UTC（北京时间 08:15）开始读取，缺文件时每 5 分钟重试，00:46 最终检查。窗口内导出器打印 `waiting` 表示仍在等待。00:45 后证据不足则发布缺口，导出端离线时 Vibe 自行记录未收到摘要。

**日更验收**要求在真实日结自动收到完整摘要，看到项目内复盘已归档，并从运行历史与 Reports 找到同一版。调度完成、缺口和仅事实版均不能代替这项验收。

## 恢复与停用

- 迟到数据按原日登记，再执行下列命令。在 Vibe 同一任务选择原研究日补报。**查漏跑日期** 会列出启用期间未归档的计划日。补报沿用原日区间。
- 同一证据重复发布时复用对应的历史报告，运行记录显示本次读到的输入修订。更正时追加 `--reason 更正事件` 等约定原因。如果有多个已登记运行，另传 `--run-id "$CORRECT_RUN_ID"` 明确选择。保留原版及完整修订链。最高修订损坏时先恢复该原件。
- 模型超时或结果不明时，先核对提供方请求记录，确定是否已计费。已授权的任务可选择原日 **补充解释**，复用项目内已校验的事实版证据。归档失败请先恢复原项目及其写权限，再按日补报。已生成的结果可本地恢复。
- 在自动化列表暂停日常任务，停止上游导出计划即可停用。删除任务可解绑，保留项目笔记。切换项目须新建绑定。管理发布区的用户负责保持原始档案及历史摘要不可变。

```bash
python -m src.nautilus_daily backfill --root "$PUB" --registry "$REG" \
  --series btc-daily --date "$DAY"
```

发布区只有 `<series>/series.json` 和 `<series>/<YYYY-MM-DD>/<revision>.json`。研究日从 00:00 之后到次日 00:00（含），期初另取日界状态。总财富包含场内权益、储备和累计提现。日变动等于已实现毛盈亏加浮盈变化，减两类手续费，加带符号的实际入账资金费。补份和提现只改变分项。缺少期初、分钟、事件或对账证据时不推断盈亏。
