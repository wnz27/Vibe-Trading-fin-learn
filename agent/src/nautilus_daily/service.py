"""Local scheduled research results. No chat session, order tools or external delivery."""

import json
import os
from collections.abc import Iterator
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

from src.config.accessor import get_env_value
from src.config.paths import get_runtime_root
from src.projects.files import locked, write_atomic
from src.projects.models import NoteRevision
from src.projects.shared import get_store
from src.scheduled_research.models import (
    NAUTILUS_DAILY,
    JobStatus,
    ScheduledResearchJob,
)
from src.scheduled_research.store import _authored_revision, default_store

from . import manual as manual_source
from . import report
from .contract import (
    DAY,
    OKX_REPAIR,
    READ_CUTOFF,
    RETRY_INTERVAL,
    REVIEW_MINUTE,
    Invalid,
    Record,
    digest,
    fingerprint,
    identifier,
    read_binding,
    read_day,
    require,
    start,
    validate,
)


def _next_review(now: datetime, planned: datetime | None = None) -> datetime:
    due = start(now.date()) + timedelta(minutes=REVIEW_MINUTE)
    # A delayed firing owns its original day. Leave today's open window due.
    if (
        planned
        and planned.date() < now.date()
        and now <= start(now.date()) + READ_CUTOFF
    ):
        return due
    return due if due > now else due + DAY


def _root() -> Path:
    path = Path(get_env_value("VIBE_NAUTILUS_ROOT"))
    require(
        path.is_absolute() and path.is_dir() and not path.is_symlink(),
        "请配置只读发布目录 VIBE_NAUTILUS_ROOT",
    )
    return path.resolve()


def _active(pid: str) -> None:
    store = get_store()
    project = store.get_project(pid)
    require(
        project
        and project.project_id == pid
        and project.status == "active"
        and os.access(store.project_dir(pid), os.W_OK),
        "项目失效、已归档或无写入权限",
    )


def _ms(when: datetime) -> int:
    return int(when.timestamp() * 1000)


def _archived_reviews(project_id: str) -> Iterator[NoteRevision]:
    # An owner annotation may have replaced the latest evidence. Original filings persist.
    store = get_store()
    for note in store.list_notes(project_id):
        for revision in store.revisions(note.note_id):
            if revision.is_nautilus_review and revision.filed_reference:
                yield revision


def _check_project_mode(project_id: str, mode: str) -> None:
    message = "请用隔离项目进行历史诊断"
    for job in default_store().load().values():
        if job.project_id == project_id and job.is_nautilus_review:
            require(job.config["binding"]["mode"] == mode, message)
    for revision in _archived_reviews(project_id):
        require(revision.evidence[0].get("mode") == mode, message)


def _waiting(series: str) -> Record:
    return dict(series_id=identifier(series), mode="simulation", pending=True)


def _job_id(project_id: str, series: str) -> str:
    return f"nautilus_{project_id}_{series}"


def _preview_due(binding: Record, job: ScheduledResearchJob | None, now: datetime) -> datetime | None:
    if binding["mode"] == "diagnostic":
        return None
    from src.scheduled_research.service import scheduler_status

    require(scheduler_status()["executable"], "请先启用定时服务并解除研究暂停")
    # Updating consent keeps the receiver's original day and retry slot.
    if job and job.is_nautilus_review:
        return None if job.paused else datetime.fromtimestamp(job.next_run_at / 1000, timezone.utc)
    return _next_review(now)


def _selection(root: Path, series: str, wait_for_source: bool) -> Record:
    try:
        binding = read_binding(root, series)
    except FileNotFoundError:
        if not wait_for_source:
            raise
        return _waiting(series)
    require(not wait_for_source, "已有正式或诊断来源，请取消等待模式并核对绑定")
    return binding


def preview(
    project_id: str,
    series: str,
    *,
    explain: bool,
    local_rules: bool = False,
    daily_model: bool = False,
    wait_for_source: bool = False,
    now: datetime | None = None,
) -> Record:
    """Validate the operator-selected project, source and optional model before consent."""
    _active(project_id)
    root = _root()
    require(sum((wait_for_source, explain, local_rules, daily_model)) <= 1, "等待接入与各解释方式须单独选择")
    binding = _selection(root, series, wait_for_source)
    require(not daily_model or binding["mode"] == "simulation", "每日一次模型解释仅适用于已接入模拟序列")
    now = now or datetime.now(timezone.utc)
    _check_project_mode(project_id, binding["mode"])
    current = default_store().get(_job_id(project_id, series))
    due = _preview_due(binding, current, now)
    plan: Record = dict(
        project_id=project_id,
        binding=binding,
        root_id=digest({"root": str(root)}),
        model=report.authorized_model()[0] if explain else "",
        local_rules=local_rules,
        daily_model=daily_model,
        next_run=due.isoformat() if due else None,
        research_date=(due.date() - DAY).isoformat() if due else None,
    )
    if current and current.is_nautilus_review and _can_update(current.config, plan):
        plan["replaces"] = _authored_revision(current)
    return plan


_CONSENT = ("model", "local_rules", "daily_model")


def _can_update(current: Record, plan: Record) -> bool:
    if current["binding"].get("pending"):
        return not plan["binding"].get("pending")
    return current["binding"] == plan["binding"] and any(
        current.get(key, False) != plan[key] for key in _CONSENT
    )


def _confirm_source(current: ScheduledResearchJob, job: ScheduledResearchJob) -> ScheduledResearchJob:
    """Update consent without replacing dates, receipts or pause state."""
    binding = job.config["binding"]
    require(
        current.is_nautilus_review
        and current.project_id == job.project_id
        and current.config["root_id"] == job.config["root_id"]
        and current.config["binding"] in (_waiting(binding["series_id"]), binding)
        and (binding["mode"] == "simulation" or current.paused)
        and current.status != JobStatus.RUNNING
        and not current.delivery_channel,
        "任务不可用或已变化，请核对任务",
    )
    current.config.update({key: job.config[key] for key in ("binding", *_CONSENT)})
    current.prompt = job.prompt
    require(default_store().update_current(current), "任务已变化，请重新预览")
    return current


def enable(plan: Record, *, now: datetime | None = None) -> ScheduledResearchJob:
    """Confirm the exact preview. Diagnostics are manual-only and never scheduled."""
    pid, series = plan["project_id"], plan["binding"]["series_id"]
    now = now or datetime.now(timezone.utc)

    _active(pid)
    target = plan["next_run"]
    job = ScheduledResearchJob(
        id=_job_id(pid, series),
        title=f"Nautilus · {series}",
        prompt=plan["binding"].get("path_id", "正式来源待接入，仅记录每日缺口"),
        project_id=pid,
        executor_kind="internal",
        internal_callable=NAUTILUS_DAILY,
        schedule=f"{REVIEW_MINUTE} 0 * * *",
        timezone="UTC",
        paused=target is None,
        created_at=_ms(now),
        next_run_at=_ms(datetime.fromisoformat(target) if target else now),
        config=plan,
    )
    with locked(_directory(job).parent / f"{pid}.lock"):
        current = default_store().get(job.id)
        pending = plan["binding"].get("pending", False)
        expected = preview(
            pid, series, explain=bool(plan["model"]), local_rules=plan.get("local_rules") is True,
            daily_model=plan.get("daily_model") is True,
            wait_for_source=pending, now=now,
        )
        require(digest(plan) == digest(expected), "预览已变化，请重新确认")
        if current and "replaces" in expected:
            with locked(_directory(job) / ".lock"):
                return _confirm_source(current, job)
        default_store().create(job)
    return job


def _current_job(job: ScheduledResearchJob) -> ScheduledResearchJob:
    current = default_store().get(job.id)
    if not current or current.created_at != job.created_at:
        raise Invalid("任务有变更，请检查运行历史")
    return current


def _check(job: ScheduledResearchJob) -> None:
    require(not default_store().research_paused, "定时研究已暂停")
    current = _current_job(job)
    require(
        current.is_nautilus_review
        and current.config == job.config
        and job.id == _job_id(job.config["project_id"], job.config["binding"]["series_id"])
        and current.project_id == job.project_id == job.config["project_id"]
        and current.paused == job.paused
        and not current.delivery_channel,
        "任务已停用、解绑或目标已变更",
    )
    _active(job.config["project_id"])


def _directory(job: ScheduledResearchJob) -> Path:
    from src.scheduling.system_jobs import is_safe_job_id

    require(is_safe_job_id(job.id), "任务标识无效")
    return get_runtime_root() / "scheduled_research" / "nautilus" / job.id


def _file(
    job: ScheduledResearchJob, entry: report.ReviewEntry, text: str, *, recovering: bool
) -> str:
    store = get_store()
    pid = job.config["project_id"]
    day = entry["research_date"]
    binding = job.config["binding"]
    previous = entry.get("previous")
    note_id = previous.split("_r")[0] if previous else None
    run_id = "nautilus_" + digest(entry)
    evidence = dict(
        kind="nautilus_daily",
        mode=binding["mode"],
        job=job.id,
        summary=entry["summary"],
        fingerprint=entry["fingerprint"],
        outcome=entry["outcome"],
        generated_at=entry["generated_at"],
        previous=previous,
    )
    with store._project_lock(pid):
        _check(job)
        if recovering:
            for prior in _archived_reviews(pid):
                if prior.run_id == run_id:
                    return _verified_reference(prior, run_id, text, evidence)
        note, _ = store.save_note(
            content=text,
            project_id=pid,
            data_as_of=(entry["summary"] or {}).get("data_as_of") or "未知",
            review_links=[],
            run_id=run_id,
            note_id=note_id,
            prior_filing=previous,
            evidence=[evidence],
            subject=(
                None
                if previous
                else f"{day} UTC · {binding['series_id']} · {binding.get('path_id', '每日复盘')}"
            ),
            verification_status="unverified",
            completeness="partial" if entry["outcome"] != "review" else "complete",
        )
        return _verified_reference(note, run_id, text, evidence)


def _verified_reference(note: NoteRevision, run_id: str, text: str, evidence: Record) -> str:
    reference = note.filed_reference
    require(
        reference
        and note.run_id == run_id
        and note.content == text
        and note.evidence == (evidence,)
        and get_store().verify_revision(note),
        "归档内容校验失败",
    )
    return str(reference)


def _read_summary(
    job: ScheduledResearchJob, day: date, state: Record
) -> tuple[Record | None, str]:
    binding = job.config["binding"]
    known = {int(k): v for k, v in state["known"].items()}
    try:
        root = _root()
        require(digest({"root": str(root)}) == job.config["root_id"], "发布位置已变更")
        published = read_binding(root, binding["series_id"])
        require(not binding.get("pending"), "已发现来源，请重新预览并确认绑定")
        require(published == binding, "来源绑定已变更")
        summary = read_day(root, binding, day, known)
        require(summary["revision"] >= max(known), "旧修订不能覆盖已归档版本")
    except FileNotFoundError:
        error = "未收到摘要"
    except Invalid as exc:
        error = str(exc)
    except OSError:
        error = "发布区读取失败"
    else:
        state["known"] = {str(k): v for k, v in known.items()}
        return summary, summary["gaps"][0] if summary["status"] == "gap" else ""
    if state["known"]:
        raise Invalid(error)
    return None, error


def _filed_review(job: ScheduledResearchJob, entry: Record) -> NoteRevision:
    """A revision in the right project may belong to a different series or day."""
    note, _ = get_store().filed_revision(entry["project_revision"])
    require(note.project_id == job.project_id, "归档项目不一致")
    require(
        note.is_nautilus_review
        and note.evidence[0].get("job") == job.id
        and note.evidence[0].get("outcome") == entry["outcome"],
        "归档任务不一致",
    )
    require(note.evidence[0].get("fingerprint") == entry["fingerprint"], "归档证据指纹不符")
    return note


def _filed_facts(job: ScheduledResearchJob, day: date, last: Record) -> Record:
    # Only the immutable project revision is authoritative for a paid supplement.
    require(last.get("outcome") == "facts", "没有可补充解释的事实版")
    summary = _filed_review(job, last).evidence[0]["summary"]
    validate(summary, job.config["binding"], day, summary["revision"])
    require(fingerprint(summary) == last["fingerprint"], "归档证据指纹不符")
    return summary


def _begin_review(
    job: ScheduledResearchJob,
    day: date,
    now: datetime,
    manual: bool,
    supplement: bool,
    state: Record,
    last: Record,
) -> Record | None:
    """Select an existing filing or stage the new evidence once."""
    # A worker may have filed this day before persisting its next scheduled time.
    if not manual and last.get("manual") is False:
        return last
    if supplement:
        if last.get("outcome") == "review":
            return last
        summary, error = _filed_facts(job, day, last), ""
    else:
        summary, error = _read_summary(job, day, state)
        if not manual and _should_wait(job, error, day, now):
            return {
                "outcome": "waiting",
                "research_date": str(day),
                "error": "等待摘要",
            }
    entry = report.ReviewEntry(
        project_id=job.config["project_id"],
        generated_at="",
        job=job.id,
        research_date=str(day),
        manual=manual,
        checked_at=now.isoformat(),
        summary=summary,
        previous=last.get("project_revision"),
        fingerprint=_input_fingerprint(day, state["binding"], summary, error),
        choices=[],
        error=error,
        reason=_reason(summary, supplement),
        outcome="gap" if error else "facts",
    )
    return _select_filing(state, entry)


def _should_wait(job: ScheduledResearchJob, error: str, day: date, now: datetime) -> bool:
    if now >= start(day + DAY) + READ_CUTOFF:
        return False
    return error == "未收到摘要" or bool(job.config["binding"].get("pending"))


def _input_fingerprint(
    day: date, binding: Record, summary: Record | None, error: str
) -> str:
    if summary:
        return fingerprint(summary)
    return digest({"gap": error, "date": str(day), "binding": binding})


def _reason(summary: Record | None, supplement: bool) -> str:
    if supplement:
        return "补充解释"
    return (summary or {}).get("reason") or "补齐缺失数据"


def _select_filing(state: Record, entry: report.ReviewEntry) -> Record | None:
    if entry["reason"] != "补充解释":
        for previous in reversed(state["history"]):
            if entry["fingerprint"] == previous["fingerprint"]:
                state["active"] = entry["fingerprint"]
                # The incoming revision can differ from the report's original evidence.
                return dict(previous, summary=entry["summary"])
    state["pending"] = entry
    return None


def _restore_binding(state: Record, binding: Record) -> None:
    """Only a receipt with no previous producer evidence can take its first binding."""
    previous = state.setdefault("binding", binding)
    if previous != binding:
        require(
            previous == _waiting(binding["series_id"])
            and binding["mode"] == "simulation"
            and not state["known"],
            "序列历史绑定已变化",
        )
        state["binding"] = binding


def _check_receipt(job: ScheduledResearchJob, day: date, entry: Record) -> None:
    require(
        entry["job"] == job.id
        and entry["project_id"] == job.project_id
        and entry["research_date"] == str(day),
        "归档任务、项目或研究日不一致",
    )


def _last_entry(job: ScheduledResearchJob, day: date, state: Record) -> Record:
    history = state["history"]
    for entry in history:
        _check_receipt(job, day, entry)
    if "active" not in state:
        return history[-1] if history else {}
    for entry in reversed(history):
        if entry["fingerprint"] == state["active"]:
            return entry
    raise Invalid("归档历史中未找到当前证据指纹")


def _review(
    job: ScheduledResearchJob,
    day: date,
    now: datetime,
    manual: bool,
    supplement: bool,
    receipt: Record,
) -> Record:
    _check(job)
    binding = job.config["binding"]
    path = _directory(job) / f"{day}.json"
    state: Record = (
        json.loads(path.read_bytes())
        if path.is_file()
        else {"history": [], "known": {}}
    )
    _restore_binding(state, binding)
    last = _last_entry(job, day, state)
    fresh = "pending" not in state
    if receipt.get("run_now"):
        try:
            _prepare_latest(job, day, fresh, now, receipt)
        except Invalid:
            receipt["failed_stage"] = "source"
            raise
    if not fresh:
        _check_receipt(job, day, state["pending"])
    else:
        result = _begin_review(job, day, now, manual, supplement, state, last)
        if result is not None:
            if "project_revision" in result:
                write_atomic(path, json.dumps(state))
            return result
        state["pending"]["run_now"] = receipt.get("run_now", False)
    return _finish_review(job, path, state, last, receipt, fresh)


def _stage_report(path: Path, state: Record) -> str:
    """Keep the original Markdown until receipt recovery no longer needs it."""
    if "pending_text" not in state:
        entry = state["pending"]
        entry["generated_at"] = entry["generated_at"] or datetime.now(timezone.utc).isoformat()
        state["pending_text"] = report.render(state["binding"], entry)
        write_atomic(path, json.dumps(state))
    return state.pop("pending_text")


def _daily_pin(path: Path, state: Record, entry: report.ReviewEntry) -> str:
    """At most one automatic attempt for a newly closed day, under the job lock."""
    closed = date.fromisoformat(entry["research_date"]) + DAY
    backfill = entry["manual"] and not entry.get("run_now")
    if backfill or state["history"] or datetime.fromisoformat(entry["checked_at"]).date() != closed:
        return ""
    pin = report.saved_pin()
    if not pin:
        return ""
    target = path.parent / "daily-model.txt"
    if not target.exists():
        write_atomic(target, pin)
    return pin if target.read_text(encoding="utf-8") == pin else ""


def _interpret(job: ScheduledResearchJob, path: Path, state: Record, *, repair: bool) -> None:
    entry: report.ReviewEntry = state["pending"]
    summary = entry["summary"]
    assert summary is not None
    daily = job.config.get("daily_model")
    if repair:
        if not (daily or job.config.get("local_rules")):
            return  # Preserve facts-only consent. Never repeat a model call for changed evidence.
        pin = ""
    else:
        pin = _daily_pin(path, state, entry) if daily else job.config["model"]
    if job.config.get("local_rules") or (daily and not pin):
        entry.update(choices=report.local_choices(summary), local_rules=True, outcome="review")
        return
    # Persist the request boundary. A crash must not repeat a paid call.
    entry["error"] = "模型请求结果未知，请核对原请求"
    write_atomic(path, json.dumps(state))
    choices, error = report.explain(summary, pin)
    entry.update(choices=choices, error=error, outcome="facts" if error else "review")


def _finish_review(
    job: ScheduledResearchJob,
    path: Path,
    state: Record,
    last: Record,
    receipt: Record,
    fresh: bool,
) -> Record:
    entry: report.ReviewEntry = state["pending"]
    summary = entry["summary"]
    require(entry["previous"] == last.get("project_revision"), "归档前版不一致")
    if last:
        _filed_review(job, last)
    receipt.update(
        input_revision=(summary or {}).get("revision"), fingerprint=entry["fingerprint"]
    )
    if summary:
        require(fingerprint(summary) == entry["fingerprint"], "归档证据指纹不符")
    if fresh and not entry["error"]:
        # The owner may have revoked consent while the producer was running.
        _check(job)
        _interpret(job, path, state, repair=receipt.get("repair") or entry["reason"] == OKX_REPAIR)
    if entry["reason"] == "补充解释" and entry["outcome"] == "facts":
        state.pop("pending")
        write_atomic(path, json.dumps(state))
        return dict(last, error=entry["error"])
    text = _stage_report(path, state)
    entry["project_revision"] = _file(job, entry, text, recovering=not fresh)
    state["history"].append(entry)
    state.pop("pending")
    state.pop("active", None)
    write_atomic(path, json.dumps(state))
    return dict(entry)


def run_review(
    job: ScheduledResearchJob,
    day: date,
    now: datetime,
    *,
    manual: bool = False,
    supplement: bool = False,
    run_now: bool = False,
    repair: bool = False,
) -> Record:
    """Produce a business receipt independent of the scheduler's dispatch status."""
    receipt = dict(
        at=_ms(now), session_id=None, tokens=None, research_date=str(day), job=job.id
    )
    if repair:
        receipt["repair"] = True
    if run_now:
        receipt["run_now"] = True
    try:
        require(manual or not job.paused, "定时任务已暂停")
        with locked(_directory(job) / ".lock"):
            result = _review(job, day, now, manual, supplement, receipt)
            receipt.update(
                outcome=result["outcome"], error=result["error"], result="completed"
            )
            if "project_revision" in result:
                note = _filed_review(job, result)
                receipt.update(
                    project_filing="filed",
                    filed_project_id=note.project_id,
                    project_revision=note.filed_reference,
                    input_revision=(result["summary"] or {}).get("revision"),
                    fingerprint=result["fingerprint"],
                )
                job.project_note_id = note.note_id
                job._last_project_revision = note.filed_reference
    except (ValueError, OSError, KeyError) as exc:
        receipt.update(
            result="failed",
            outcome="failed",
            project_filing="failed",
            error=(
                str(exc)
                if isinstance(exc, Invalid)
                else "归档失败，请检查存储和项目权限"
            ),
        )
    return receipt


def _prepare_latest(job: ScheduledResearchJob, day: date, fresh: bool, now: datetime, receipt: Record) -> None:
    # Recovery owns the staged answer, even when the original publication is offline.
    if not fresh:
        require(manual_source.runner(job.config["binding"]), "未配置本机 OKX 日结程序")
        return
    root = _root()
    require(digest({"root": str(root)}) == job.config["root_id"], "发布位置已变更")
    try:
        complete = manual_source.prepare(root, job.config["binding"], day)
        _file_repairs(job, day, now, receipt)
        require(complete, "OKX 日结未完成，请检查行情、盘口和上游退出记录")
    except OSError as exc:
        raise Invalid("无法读取本机研究来源") from exc


def _repairs(job: ScheduledResearchJob, latest: date) -> Iterator[tuple[date, Record]]:
    root, binding = _root(), job.config["binding"]
    blocked = {r["research_date"] for r in job.run_history if r.get("failed_stage") == "source"}
    for path in sorted((root / binding["series_id"]).glob("????-??-??/1.json")):
        key = path.parent.name
        retry = key in blocked and key < str(latest)
        if key > str(latest) or not (retry or path.with_name("2.json").exists()):
            continue
        day = date.fromisoformat(key)
        summary = read_day(root, binding, day)
        if retry or summary["reason"] == OKX_REPAIR:
            yield day, summary


def _file_repairs(job: ScheduledResearchJob, latest: date, now: datetime, receipt: Record) -> None:
    """Recover unfiled corrections even if the producer finished on an earlier click."""
    _check(job)
    filed = {r.get("fingerprint") for r in job.run_history if r.get("project_revision")}
    for day, summary in _repairs(job, latest):
        evidence = fingerprint(summary)
        if summary["status"] != "complete" or evidence in filed:
            continue
        if day < latest:
            result = run_review(job, day, now, manual=True, repair=True)
            job.run_history.insert(0, result)
            require(
                result.get("project_revision") and result["fingerprint"] == evidence,
                f"{day} 盘口修订归档失败，请重试",
            )
        receipt.setdefault("repaired_dates", []).append(str(day))


def replay_day(job_id: str, day: date | None, *, supplement: bool = False) -> Record:
    """An explicit date reads published evidence. Run now fixes the last UTC close once."""
    store = default_store()
    job = store.get(job_id)
    now = datetime.now(timezone.utc)
    run_now = day is None
    if day is None:
        day = now.date() - DAY
    if (
        not job
        or not job.is_nautilus_review
        or job.status == JobStatus.RUNNING
        or day >= now.date()
    ):
        raise Invalid("任务不可用、正在执行或研究日尚未结束")
    with locked(_directory(job) / ".lock"):
        current = _current_job(job)
        require(current.status != JobStatus.RUNNING, "任务有变更，请检查运行历史")
        receipt = run_review(current, day, now, manual=True, supplement=supplement, run_now=run_now)
        current.run_history.insert(0, receipt)
        require(store.update_current(current), "任务有变更，请检查运行历史")
        if receipt.get("failed_stage") == "source":
            raise Invalid(receipt["error"])
        return receipt


def _paused_at(job: ScheduledResearchJob, due: datetime) -> bool:
    stamp = _ms(due)
    return any(
        begin <= stamp and (end is None or stamp < end)
        for begin, end in job.config.get("pauses", [])
    )


def _has_filing(path: Path) -> bool:
    return path.is_file() and bool(json.loads(path.read_bytes())["history"])


def missed_days(job: ScheduledResearchJob, now: datetime | None = None) -> list[str]:
    """List unfiled scheduled days, excluding intervals paused by the owner."""
    if not job.config["next_run"]:
        return []
    now = now or datetime.now(timezone.utc)
    due = datetime.fromisoformat(job.config["next_run"])
    waiting = {
        r["research_date"] for r in job.run_history if r.get("outcome") == "waiting"
    }
    missed = []
    while due <= now:
        day = str(due.date() - DAY)
        path = _directory(job) / f"{day}.json"
        pending = day in waiting and now <= start(due.date()) + READ_CUTOFF
        if not pending and not _paused_at(job, due):
            if not _has_filing(path):
                missed.append(day)
        due += DAY
    return missed


def scheduled(job: ScheduledResearchJob, now_ms: int) -> None:
    """Keep the original target across delayed launches, restarts and the read window."""
    require(job.config["binding"]["mode"] == "simulation", "诊断只能手动演练")
    now = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
    planned = datetime.fromtimestamp(job.next_run_at / 1000, timezone.utc)
    day = planned.date() - DAY
    entry = run_review(job, day, now)
    if job.run_history and job.run_history[0].get("outcome") == "waiting":
        job.run_history.pop(0)
    job.run_history.insert(0, entry)
    if entry["outcome"] == "waiting":
        job.next_run_at = _ms(min(now + RETRY_INTERVAL, start(day + DAY) + READ_CUTOFF))
    else:
        job.next_run_at = _ms(_next_review(now, planned))
