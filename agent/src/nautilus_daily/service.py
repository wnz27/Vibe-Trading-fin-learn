"""Local scheduled research results. No chat session, order tools or external delivery."""

import json
import os
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

from src.config.accessor import get_env_value
from src.config.paths import get_runtime_root
from src.projects.files import locked, write_atomic
from src.projects.shared import get_store
from src.scheduled_research.models import (
    NAUTILUS_DAILY,
    JobStatus,
    ScheduledResearchJob,
)
from src.scheduled_research.store import default_store

from . import report
from .contract import (
    DAY,
    READ_CUTOFF,
    RETRY_INTERVAL,
    REVIEW_MINUTE,
    Invalid,
    Record,
    digest,
    fingerprint,
    read_binding,
    read_day,
    require,
    start,
)


def _next_review(now: datetime, planned: datetime | None = None) -> datetime:
    due = start(now.date()) + timedelta(minutes=REVIEW_MINUTE)
    # A delayed firing owns its original day. Leave today's open window due.
    if planned and planned.date() < now.date() and now <= start(now.date()) + READ_CUTOFF:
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


def preview(
    project_id: str, series: str, *, explain: bool, now: datetime | None = None
) -> Record:
    """Validate the operator-selected project, source and optional model before consent."""
    _active(project_id)
    root = _root()
    binding = read_binding(root, series)
    now = now or datetime.now(timezone.utc)
    due = _next_review(now)
    diagnostic = binding["mode"] == "diagnostic"
    for existing in default_store().load().values():
        if existing.project_id == project_id and existing.is_nautilus_review:
            require(
                existing.config["binding"]["mode"] == binding["mode"],
                "请用隔离项目进行历史诊断",
            )
    # Deleting an automation leaves the project's archived evidence in place.
    for note in get_store().list_notes(project_id):
        for evidence in note.evidence:
            if evidence.get("kind") == "nautilus_daily":
                require(evidence["mode"] == binding["mode"], "请用隔离项目进行历史诊断")
    if not diagnostic:
        from src.scheduled_research.service import scheduler_status

        require(scheduler_status()["executable"], "请先启用定时服务并解除研究暂停")
    return dict(
        project_id=project_id,
        binding=binding,
        root_id=digest({"root": str(root)}),
        model=report.authorized_model()[0] if explain else "",
        next_run=None if diagnostic else due.isoformat(),
        research_date=None if diagnostic else (due.date() - DAY).isoformat(),
    )


def enable(plan: Record, *, now: datetime | None = None) -> ScheduledResearchJob:
    """Confirm the exact preview. Diagnostics are manual-only and never scheduled."""
    pid, series = plan["project_id"], plan["binding"]["series_id"]
    now = now or datetime.now(timezone.utc)

    _active(pid)
    target = plan["next_run"]
    job = ScheduledResearchJob(
        id=f"nautilus_{pid}_{series}",
        title=f"Nautilus · {series}",
        prompt=plan["binding"]["path_id"],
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
        require(
            plan == preview(pid, series, explain=bool(plan["model"]), now=now),
            "预览已变化，请重新确认",
        )
        default_store().create(job)
    return job


def _check(job: ScheduledResearchJob) -> None:
    current = default_store().get(job.id)
    require(
        current
        and current.is_nautilus_review
        and current.config == job.config
        and job.id == f'nautilus_{job.project_id}_{job.config["binding"]["series_id"]}'
        and current.project_id == job.project_id == job.config["project_id"]
        and current.created_at == job.created_at
        and (not current.paused or job.config["binding"]["mode"] == "diagnostic")
        and not current.delivery_channel
        and not default_store().research_paused,
        "任务已停用、解绑或目标已变更",
    )
    _active(job.config["project_id"])


def _directory(job: ScheduledResearchJob) -> Path:
    from src.scheduling.system_jobs import is_safe_job_id

    require(is_safe_job_id(job.id), "任务标识无效")
    return get_runtime_root() / "scheduled_research" / "nautilus" / job.id


def _file(job: ScheduledResearchJob, entry: report.ReviewEntry) -> str:
    store = get_store()
    pid = job.config["project_id"]
    day = entry["research_date"]
    binding = job.config["binding"]
    previous = entry.get("previous")
    note_id = previous.split("_r")[0] if previous else None
    text = report.render(binding, entry)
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
                else f'{day} UTC · {binding["series_id"]} · {binding["path_id"]}'
            ),
            verification_status="unverified",
            completeness="partial" if entry["outcome"] != "review" else "complete",
        )
        require(
            note.filed_reference
            and note.run_id == run_id
            and note.content == text
            and store.verify_revision(note),
            "归档内容校验失败",
        )
        return str(note.filed_reference)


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
    history = state["history"]
    last = history[-1] if history else {}
    entry: report.ReviewEntry | None = state.get("pending")
    require(state.setdefault("binding", binding) == binding, "序列历史绑定已变化")
    if entry and entry["reason"] == "补充解释" and entry["outcome"] == "facts":
        state.pop("pending")
        write_atomic(path, json.dumps(state))
        return dict(last, error=entry["error"])
    fresh = entry is None
    if entry is None:
        error = ""
        if supplement:
            require(
                last.get("outcome") in ("facts", "review"), "没有可补充解释的事实版"
            )
            if last["outcome"] == "review":
                return last
            summary = last["summary"]
        else:
            summary = None
            try:
                root = _root()
                require(
                    digest({"root": str(root)}) == job.config["root_id"],
                    "发布位置已变更",
                )
                require(
                    read_binding(root, binding["series_id"]) == binding,
                    "来源绑定已变更",
                )
                known = {int(k): v for k, v in state["known"].items()}
                summary = read_day(root, binding, day, known)
                require(
                    summary["revision"] >= max(known, default=0),
                    "旧修订不能覆盖已归档版本",
                )
                state["known"] = {str(k): v for k, v in known.items()}
            except FileNotFoundError:
                if not manual and now < start(day + DAY) + READ_CUTOFF:
                    return {
                        "outcome": "waiting",
                        "research_date": str(day),
                        "error": "等待摘要",
                    }
                error = "未收到摘要"
            except Invalid as exc:
                error = str(exc)
            except OSError:
                error = "发布区读取失败"
            if error and state["known"]:
                raise Invalid(error)
            if summary and summary["status"] == "gap":
                error = summary["gaps"][0]
        fp = (
            fingerprint(summary)
            if summary
            else digest({"gap": error, "date": str(day), "binding": binding})
        )
        if not supplement and fp == last.get("fingerprint"):
            write_atomic(path, json.dumps(state))
            return last
        entry = report.ReviewEntry(
            project_id=job.config["project_id"],
            generated_at="",
            job=job.id,
            research_date=str(day),
            manual=manual,
            checked_at=now.isoformat(),
            summary=summary,
            previous=last.get("project_revision"),
            fingerprint=fp,
            choices=[],
            error=error,
            reason=(
                "补充解释"
                if supplement
                else (summary or {}).get("reason") or "补齐缺失数据"
            ),
            outcome="gap" if error else "facts",
        )
        state["pending"] = entry
    receipt.update(
        input_revision=(entry["summary"] or {}).get("revision"),
        fingerprint=entry["fingerprint"],
    )
    if entry["summary"]:
        require(
            fingerprint(entry["summary"]) == entry["fingerprint"], "归档证据指纹不符"
        )
    if fresh and not entry["error"]:
        summary = entry["summary"]
        # A crash between request and receipt must never repeat a paid call.
        entry["error"] = "模型请求结果未知，请核对原请求"
        write_atomic(path, json.dumps(state))
        assert summary is not None
        choices, error = report.explain(summary, job.config["model"])
        if supplement and error:
            state.pop("pending")
            write_atomic(path, json.dumps(state))
            return dict(last, error=error)
        entry.update(
            choices=choices, error=error, outcome="facts" if error else "review"
        )
    if not entry["generated_at"]:
        entry["generated_at"] = datetime.now(timezone.utc).isoformat()
    write_atomic(path, json.dumps(state))
    reference = _file(job, entry)
    entry["project_revision"] = reference
    history.append(entry)
    state.pop("pending")
    write_atomic(path, json.dumps(state))
    return dict(entry)


def run_review(
    job: ScheduledResearchJob,
    day: date,
    now: datetime,
    *,
    manual: bool = False,
    supplement: bool = False,
) -> Record:
    """Produce a business receipt independent of the scheduler's dispatch status."""
    receipt = dict(
        at=_ms(now), session_id=None, tokens=None, research_date=str(day), job=job.id
    )
    try:
        with locked(_directory(job) / ".lock"):
            result = _review(job, day, now, manual, supplement, receipt)
            receipt.update(
                outcome=result["outcome"], error=result["error"], result="completed"
            )
            if "project_revision" in result:
                note, _ = get_store().filed_revision(result["project_revision"])
                require(note.project_id == job.project_id, "归档项目不一致")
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


def replay_day(job_id: str, day: date, *, supplement: bool = False) -> Record:
    """Backfill a closed day, or explicitly upgrade its frozen facts-only edition."""
    store = default_store()
    job = store.get(job_id)
    now = datetime.now(timezone.utc)
    if (
        not job
        or not job.is_nautilus_review
        or job.status == JobStatus.RUNNING
        or day >= now.date()
    ):
        raise Invalid("任务不可用、正在执行或研究日尚未结束")
    with locked(_directory(job) / ".lock"):
        current = store.get(job_id)
        if (
            not current
            or current.created_at != job.created_at
            or current.status == JobStatus.RUNNING
        ):
            raise Invalid("任务有变更，请检查运行历史")
        receipt = run_review(current, day, now, manual=True, supplement=supplement)
        current.run_history.insert(0, receipt)
        require(store.update_current(current), "任务有变更，请检查运行历史")
        return receipt


def missed_days(job: ScheduledResearchJob, now: datetime | None = None) -> list[str]:
    """List unfiled scheduled days, excluding intervals paused by the owner."""
    if not job.config["next_run"]:
        return []
    now = now or datetime.now(timezone.utc)
    due = datetime.fromisoformat(job.config["next_run"])
    waiting = {r["research_date"] for r in job.run_history if r.get("outcome") == "waiting"}
    missed = []
    while due <= now:
        day = str(due.date() - DAY)
        path = _directory(job) / f"{day}.json"
        pending = day in waiting and now <= start(due.date()) + READ_CUTOFF
        if not pending and not any(
            begin <= _ms(due) < (end or _ms(now) + 1)
            for begin, end in job.config.get("pauses", [])
        ):
            if not path.exists() or not json.loads(path.read_bytes())["history"]:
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
