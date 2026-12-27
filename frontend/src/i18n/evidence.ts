import i18n from "./index";

export const evidence = {
  view: "View data evidence", unavailable: "Evidence unavailable", unlinked: "No linked snapshot",
  picker: "Instrument and snapshot", back: "Back to original review", outside: "Not used by the original run",
  gap: "Gap", news: "News", fundamentals: "Financial disclosures", complete: "Complete",
  partial: "Partial", unknown: "Time unknown", empty: "No matching disclosures",
  published: "Published", available: "Available", wrong: "The response does not match this selection.",
  start: "Start (UTC)", end: "End, exclusive (UTC)", cutoff: "Decision cutoff (UTC)", read: "Read interval",
  invalid: "The end must be after the start.", noBars: "No available bars", noRun: "No linked run",
  snapshot: "Snapshot", coverage: "Coverage", references: "Snapshot references", previous: "Prior version",
  rules: "Rules", factor: "Adjustment factor", source: "Source", run: "Run and frozen inputs",
  openTime: "Open (UTC)", closeTime: "Close (UTC)", raw: "Raw volume", date: "Trading day",
  fill: "Simulated fills", position: "Positions", shift: "First difference", page: "Bars",
  hover: "Move the crosshair over a candle to compare OHLCV.", failure: "Chart unavailable",
  none: "N/A", extra: "Available after close", missing: "No matching bar",
  first: "First published", collected: "Collected", effective: "Effective", duplicates: "Duplicates",
  closed: "Market closed", halt: "Trading halt", break: "Session break",
  book: "Best bid / ask", funding: "Funding rate", count: "Received / expected",
  input: "Frozen input", inputRange: "Read snapshot range",
};
const zh: typeof evidence = {
  view: "查看数据依据", unavailable: "数据依据暂不可用", unlinked: "未关联快照",
  picker: "标的和快照", back: "返回原复盘", outside: "未用于原运行",
  gap: "数据缺口", news: "新闻", fundamentals: "财报", complete: "完整",
  partial: "部分覆盖", unknown: "时间不明", empty: "无匹配记录",
  published: "公开", available: "可用", wrong: "返回的数据与本次选择不符。",
  start: "起点（UTC）", end: "终点，不含（UTC）", cutoff: "决策截止（UTC）", read: "读取区间",
  invalid: "终点须晚于起点。", noBars: "当前区间无可用行情", noRun: "无关联运行",
  snapshot: "快照", coverage: "覆盖", references: "快照引用", previous: "前一版本",
  rules: "规则", factor: "复权因子", source: "来源", run: "运行与冻结输入",
  openTime: "开盘（UTC）", closeTime: "收盘（UTC）", raw: "原始量", date: "交易日",
  fill: "模拟成交", position: "持仓", shift: "首个差异", page: "行情明细",
  hover: "移动十字光标选中原始柱，核对开高低收与成交量。", failure: "图表不可用",
  none: "不适用", extra: "收盘后才可用", missing: "无对应行情",
  first: "首次公开", collected: "采集", effective: "生效", duplicates: "重复",
  closed: "休市", halt: "停牌", break: "盘中休息",
  book: "买一 / 卖一", funding: "资金费率", count: "实得 / 预期",
  input: "冻结输入", inputRange: "读取快照覆盖区间",
};
i18n.addResourceBundle("en", "evidence", evidence);
i18n.addResourceBundle("zh-CN", "evidence", zh);
