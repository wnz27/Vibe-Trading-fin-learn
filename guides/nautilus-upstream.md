# 将现有 v2 日账本任务接入复盘

仅在 Nautilus 主机上，使用 Linux 或 macOS 和 Python 3.11 以上版本。先确认已有研究任务按日产生正式模拟账本。固定历史窗口的 `perp_tranche run` 受原有样本外登记约束，不能把它设成每日重跑任务。只有历史诊断时，请先做[隔离演练](nautilus-daily.md#先用历史诊断试跑)。

## 上游需要提供什么

- 每次运行创建独立的 `$RUNS/run-<32 位小写十六进制 ID>` 目录。上游进程将这个新目录的绝对路径单独输出在标准输出首行，后续可继续打印进度。
- 使用和 v2 `perp_tranche` 一致的 `run.json`、`freeze.json`、`report.html` 和路径产物。正式运行必须以零退出码结束，`diagnostic=false`、`status=passed`，冻结范围覆盖研究日。原始 `validation.json` 必须和运行清单里的校验哈希、引擎、源码及依赖版本匹配，全部场景通过。
- 路径内的 `wealth.csv.gz`、`events.jsonl`、`metrics.json`、`terminal.json` 及适用时的 `prefix.json` 必须列入 `run.json.artifacts`。日结导出时还会核对分钟覆盖、事件顺序和当日账目。
- 发布区 `PUB` 只向 Vibe 提供只读摘要。原始目录 `RUNS`、校验文件 `VALIDATION` 和私有登记目录 `REG` 均须放在发布区之外。

## 一次日结只启动一次上游

在**已有日账本计划任务中**用下方命令替换原启动命令。不要将此命令放到每五分钟的导出检查中。原任务若已通过退出钩子执行 `register`，两种接入方式选一种即可。

`VIBE` 是本仓根目录，`V2_PY` 是 v2 环境的 Python 绝对路径。`PRODUCER` 指向已有的日账本程序，保留该程序原来的参数和工作目录。`PLANNED` 取调度器最初计划的带时区时刻。比如 `2025-04-09T08:10:00+08:00` 对应研究日 `2025-04-08`。子进程可直接读取 `NAUTILUS_RESEARCH_DATE`，延迟启动仍沿用原日。

```bash
PYTHONPATH="$VIBE/agent" "$V2_PY" -m src.nautilus_daily.upstream \
  --root "$PUB" --registry "$REG" --runs "$RUNS" \
  --series btc-daily --source perp --planned "$PLANNED" \
  --validation "$VALIDATION" --bind-path BTCUSDT-50000-adaptive \
  -- env PYTHONPATH="${PYTHONPATH:-}" "$PRODUCER" --runs "$RUNS" --validation "$VALIDATION"
```

首次使用 `--bind-path` 明确路径。校验通过后先保存 `$REG/btc-daily/<研究日>/<运行 ID>.json`，再发布 `$PUB/btc-daily/series.json`。此后可省略 `--bind-path`。按[日更说明](nautilus-daily.md#配置日更)启用独立导出计划和 Vibe 复盘。

同一序列始终使用同一个私有登记目录。启动前会独占创建并持久保存 `$REG/.btc-daily-<研究日>.attempt`，仅任务所属用户可读写。即使上游中途退出、机器重启或登记写入失败，同日也会拒绝再次启动。保留尝试标记和样本外登记。

## 中断与恢复

保留原始产物和退出日志。已绑定的序列在检查窗口结束后，进程非零退出会显示「研究未成功结束」，已尝试启动但缺少回执会显示「上游已尝试，结束登记未完成」。这些提示不包含上游的异常文本或目录。

先人工核对原定研究日、退出记录、运行 ID、原始校验文件和样本外登记。只有能证明原任务正常退出且产物有效时，才按原日执行 [bind 与 register](nautilus-daily.md#配置日更) 恢复缺失的步骤。有效的成功登记优先于尝试标记。如已发布缺口，再按[补报说明](nautilus-daily.md#恢复与停用)补齐原日。若进程失败或无法证实成功退出，保留缺口，不重跑正式研究。
