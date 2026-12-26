"""Run the local pre-market brief inside Vibe's existing scheduled research worker."""

import time
from datetime import datetime
from zoneinfo import ZoneInfo

from src.config.paths import get_runtime_root
from src.premarket import build_brief, validate_watchlist
from src.projects.models import NoteRevision
from src.projects.shared import get_store
from src.scheduled_research.models import PREMARKET, ScheduledResearchJob
from src.scheduled_research.service import scheduler_status
from src.scheduled_research.store import default_store
from src.scheduling.triggers import next_due

SCHEDULE = "30 8 * * 1-5"
ZONE = "Asia/Shanghai"
PREMARKET_DIRNAME = "premarket"
SNAPSHOT = "snapshot.json"


def _active(project_id: str) -> None:
    project = get_store().get_project(project_id)
    if not project or project.status != "active":
        raise ValueError("请选择有效的研究项目")


def enable(
    project_id: str, watchlist: list[str], *, include_portfolio: bool, now_ms: int | None = None
) -> ScheduledResearchJob:
    """Create a local-only weekday briefing.

    Args:
        project_id: Active project receiving the brief.
        watchlist: Fixed symbols, or an empty list to follow the snapshot.
        include_portfolio: Read holdings from Vibe's saved portfolio.
        now_ms: Optional scheduling clock in Unix milliseconds.

    Returns:
        The persisted job with its first planned time.
    """
    _active(project_id)
    if not scheduler_status()["executable"]:
        raise ValueError("请先启用定时研究服务并解除暂停")
    now = int(time.time() * 1000) if now_ms is None else now_ms
    job = ScheduledResearchJob(
        id=f"premarket_{project_id}",
        title="盘前简报",
        prompt="自选行情、公告与持仓快照",
        project_id=project_id,
        executor_kind="internal",
        internal_callable=PREMARKET,
        schedule=SCHEDULE,
        timezone=ZONE,
        created_at=now,
        next_run_at=next_due(SCHEDULE, now, ZONE),
        config={"watchlist": validate_watchlist(watchlist), "include_portfolio": include_portfolio},
    )
    default_store().create(job)
    return job


def _check(job: ScheduledResearchJob) -> str:
    jobs = default_store()
    current = jobs.get(job.id)
    pid = job.project_id
    if not current or current.paused or jobs.research_paused or current.delivery_channel:
        raise ValueError("任务不可用")
    if not pid or job.id != f"premarket_{pid}" or not current.is_premarket:
        raise ValueError("任务或项目绑定发生变化")
    if (current.project_id, current.created_at, current.config) != (pid, job.created_at, job.config):
        raise ValueError("任务已被替换")
    _active(pid)
    return pid


def _previous_sync(job: ScheduledResearchJob) -> datetime | None:
    for receipt in job.run_history:
        if receipt.get("announcement_sync"):
            return datetime.fromisoformat(receipt["announcement_sync"])
    return None


def _file(job: ScheduledResearchJob, cutoff: datetime) -> NoteRevision:
    pid = _check(job)
    store = get_store()
    day = cutoff.date().isoformat()
    run_id = f"{job.id}_{day}"
    brief = build_brief(
        as_of=cutoff,
        watchlist=job.config["watchlist"],
        include_portfolio=job.config["include_portfolio"],
        source=get_runtime_root() / PREMARKET_DIRNAME / SNAPSHOT,
        previous_sync=_previous_sync(job),
    )
    with store._project_lock(pid):
        _check(job)
        # A previous worker may have committed the note before its scheduler receipt.
        for latest in store.list_notes(pid):
            history = [latest] if latest.revision_number == 1 else store.revisions(latest.note_id)
            for prior in history:
                if prior.run_id == run_id and prior.is_premarket and prior.filed_reference:
                    return prior
        note, _ = store.save_note(
            project_id=pid,
            subject=f"{day} · 盘前简报",
            content=brief["content"],
            run_id=run_id,
            data_as_of=brief["data_as_of"],
            verification_status="unverified",
            completeness="partial" if brief["gaps"] else "complete",
            review_links=[],
            evidence=[dict(kind="premarket", cutoff=cutoff.isoformat(), job=job.id,
                           sources=brief["evidence"], gaps=brief["gaps"])],
        )
        if not note.filed_reference:
            raise ValueError("归档引用缺失")
        return store.filed_revision(note.filed_reference)[0]


def scheduled(job: ScheduledResearchJob, now_ms: int) -> None:
    """Use the latest due weekday cutoff, never the late worker's wall clock."""
    planned = job.next_run_at
    while (following := next_due(SCHEDULE, planned, ZONE)) <= now_ms:
        planned = following
    cutoff = datetime.fromtimestamp(planned / 1000, ZoneInfo(ZONE))
    receipt = dict(at=now_ms, session_id=None, tokens=None, research_date=str(cutoff.date()), job=job.id)
    try:
        note = _file(job, cutoff)
    except (ValueError, OSError, KeyError):
        receipt.update(result="failed", outcome="failed", project_filing="failed",
                       error="盘前简报归档失败，请检查项目、绑定或本地数据")
    else:
        job.project_note_id = note.note_id
        job._last_project_revision = note.filed_reference
        for source in note.evidence[0]["sources"]:
            if source["kind"] == "announcements":
                receipt["announcement_sync"] = source["as_of"]
        receipt.update(result="completed", project_filing="filed", filed_project_id=note.project_id,
                       project_revision=note.filed_reference, error="",
                       outcome="gap" if note.completeness == "partial" else "review")
    job.run_history.insert(0, receipt)
    job.next_run_at = following
