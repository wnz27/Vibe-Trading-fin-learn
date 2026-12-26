# 按 UTC 自动导出 Nautilus 每日摘要

在 Nautilus 主机使用 Python 3.11+。此入口只读取[上游已登记的正式模拟账本](nautilus-upstream.md)，不会启动策略或调用模型。已有按原计划时间执行的 `nautilus_daily daily --planned` 任务时，两种导出方式选一种。

## 一次启用

`VIBE` 为本仓根目录，`V2_PY` 为 v2 环境的 Python 路径。`PUB` 是 Vibe 可只读访问的发布区。`REG` 是上游登记使用的同一私有目录，须在发布区外。均使用绝对路径。

```bash
PYTHONPATH="$VIBE/agent" "$V2_PY" -m src.nautilus_daily.dispatch \
  --root "$PUB" --registry "$REG" --series btc-daily --enable
```

可以先启用，再让上游完成首次正式绑定。未绑定时只记录启用时点，输出 `waiting`，不生成模拟数据或缺口报告。首次看到正式绑定后，从启用以来最早已登记的计划日开始。若无登记，从仍开放的窗口或下一个窗口开始。历史诊断只允许[手动演练](nautilus-daily.md#先用历史诊断试跑)。

## 周期触发

将下方命令交给本地调度器，设为每个整 5 分钟和服务启动时执行。macOS LaunchAgent 中使用同一解释器、参数和 `PYTHONPATH` 的实际绝对路径。保留 `REG/.dispatch/btc-daily.json`，其中记录启用时点、发布位置、正式绑定和下一次 UTC 计划时刻。重复启用不会重置进度。

```bash
PYTHONPATH="$VIBE/agent" "$V2_PY" -m src.nautilus_daily.dispatch \
  --root "$PUB" --registry "$REG" --series btc-daily
```

调度器只负责唤醒。导出器每天 00:10 UTC 开始检查前一研究日，每 5 分钟重查，00:45 仍无合格登记时发布缺口。时间窗外只处理尚未完成的计划日。没有新产物时输出 `waiting`。完成后逐行输出已发布或已恢复的路径。查看摘要的 `status` 判断完整性，再按[日更验收](nautilus-daily.md#配置日更)核实 Vibe 项目中的复盘。

## 停用与恢复

- 停止周期触发即可停止导出。保留进度文件后重启会补查中断期间的计划日，不会再次运行上游。
- 已发布的版本保持不变。迟到数据和已发布缺口需按[原日补报](nautilus-daily.md#恢复与停用)。
- 若旧修订校验失败，命令会报告出错的研究日，保留待处理位置，继续尝试其他到期日。恢复损坏的原件后再次执行周期命令。
