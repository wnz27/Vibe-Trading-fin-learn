"""Recovery must preserve the evidence and identity of each filed UTC review."""

import json

import pytest

from src.nautilus_daily import report
from src.nautilus_daily.contract import Invalid
from src.nautilus_daily.exporter import publish
from src.nautilus_daily.service import enable, preview, replay_day
from src.scheduled_research import service as scheduler
from src.scheduled_research.store import default_store

from .test_nautilus_daily import FIRST, SERIES, daily as daily, project as project, replay as replay, write


@pytest.fixture
def review(project, replay):
    store, pid = project
    root, run = replay
    job = enable(preview(pid, SERIES, explain=True))
    return store, job, publish(root, SERIES, FIRST, run=run)


def test_supplement_uses_filed_facts_even_if_cache_changed(review, tmp_path, monkeypatch):
    store, job, path = review
    monkeypatch.setattr(report, "authorized_model", lambda: ("offline", lambda _: "bad reply"))
    first = replay_day(job.id, FIRST)
    assert first["outcome"] == "facts"
    original, _ = store.filed_revision(first["project_revision"])
    path.unlink()
    retry = replay_day(job.id, FIRST, supplement=True)
    assert retry["outcome"] == "facts" and retry["project_revision"] == first["project_revision"]
    cache = tmp_path / "home" / "scheduled_research" / "nautilus" / job.id / f"{FIRST}.json"
    state = json.loads(cache.read_bytes())
    state["history"][-1]["summary"]["opening"]["unexpected"] = "unverified"
    write(cache, state)

    sent = []

    def choose(data):
        sent.append(data)
        return '["execution"]'

    monkeypatch.setattr(report, "authorized_model", lambda: ("offline", choose))
    upgraded = replay_day(job.id, FIRST, supplement=True)
    assert upgraded["outcome"] == "review"
    assert sent[0]["facts"]["opening"] == original.evidence[0]["summary"]["opening"]
    assert upgraded["fingerprint"] == first["fingerprint"]


def test_returning_to_earlier_evidence_reuses_its_review(review, monkeypatch):
    store, job, path = review
    original = json.loads(path.read_bytes())
    first = replay_day(job.id, FIRST)
    write(path.with_name("2.json"), dict(original, revision=2, supersedes=1, reason="更正事件", signals=2))
    second = replay_day(job.id, FIRST)
    assert second["project_revision"] != first["project_revision"]
    assert replay_day(job.id, FIRST, supplement=True)["project_revision"] == second["project_revision"]

    write(path.with_name("3.json"), dict(original, revision=3, supersedes=2, reason="更正事件"))
    monkeypatch.setattr(
        report, "authorized_model", lambda: ("offline", lambda _: pytest.fail("duplicate request"))
    )
    for supplement in (False, True):
        restored = replay_day(job.id, FIRST, supplement=supplement)
        assert restored["project_revision"] == first["project_revision"]
    assert len(store.filed_revision(first["project_revision"])[1]) == 2


def test_receipt_recovery_keeps_original_despite_template_update(review, monkeypatch):
    store, job, _ = review
    save = store.save_note

    def interrupted(**kwargs):
        save(**kwargs)
        raise OSError("filing succeeded but receipt was lost")

    with monkeypatch.context() as fault:
        fault.setattr(store, "save_note", interrupted)
        assert replay_day(job.id, FIRST)["outcome"] == "failed"
    (original,) = store.list_notes(job.project_id)
    render = report.render
    monkeypatch.setattr(report, "render", lambda binding, entry: render(binding, entry) + "\nNew layout")

    def read_only(**kwargs):
        raise OSError("project storage no longer accepts new notes")

    monkeypatch.setattr(store, "save_note", read_only)
    recovered = replay_day(job.id, FIRST)
    assert recovered["project_revision"] == original.filed_reference
    assert len(store.list_notes(job.project_id)) == 1


def test_historical_diagnostic_still_isolates_project_after_manual_revision(project, daily, monkeypatch):
    store, pid = project
    job = enable(preview(pid, SERIES, explain=False))
    receipt = replay_day(job.id, FIRST)
    original, _ = store.filed_revision(receipt["project_revision"])
    store.save_note(
        note_id=original.note_id,
        content="Owner annotation",
        data_as_of=str(FIRST),
        source="user",
        evidence=[],
    )
    assert default_store().delete(job.id)
    monkeypatch.setattr(scheduler, "scheduler_status", lambda: {"executable": True})
    with pytest.raises(Invalid, match="隔离"):
        preview(pid, "daily", explain=False)


def test_receipt_distinguishes_republished_input_from_original_report(review):
    _, job, path = review
    original = json.loads(path.read_bytes())
    first = replay_day(job.id, FIRST)
    write(path.with_name("2.json"), dict(original, revision=2, supersedes=1, reason="更正事件"))
    repeated = replay_day(job.id, FIRST)
    assert repeated["project_revision"] == first["project_revision"]
    assert repeated["input_revision"] == 2


@pytest.mark.parametrize("action", ["repeat", "correct", "recover"])
def test_cached_link_to_another_day_cannot_reuse_or_amend_its_note(review, replay, tmp_path, monkeypatch, action):
    from datetime import timedelta

    store, job, path = review
    root, run = replay
    other_day = FIRST + timedelta(days=1)
    publish(root, SERIES, other_day, run=run)
    original = replay_day(job.id, FIRST)
    other = replay_day(job.id, other_day)
    cache = tmp_path / "home" / "scheduled_research" / "nautilus" / job.id / f"{FIRST}.json"
    if action != "repeat":
        data = json.loads(path.read_bytes())
        write(path.with_name("2.json"), dict(data, revision=2, supersedes=1, reason="更正事件", signals=2))
    if action == "recover":
        def interrupted(**kwargs):
            raise OSError("filing interrupted")

        with monkeypatch.context() as fault:
            fault.setattr(store, "save_note", interrupted)
            assert replay_day(job.id, FIRST)["outcome"] == "failed"
        state = json.loads(cache.read_bytes())
        state["pending"]["previous"] = other["project_revision"]
    else:
        state = json.loads(cache.read_bytes())
        state["history"][0]["project_revision"] = other["project_revision"]
    write(cache, state)

    calls = []
    monkeypatch.setattr(report, "authorized_model", lambda: ("offline", lambda _: calls.append(1) or '["execution"]'))
    result = replay_day(job.id, FIRST)
    assert result["outcome"] == "failed" and "project_revision" not in result
    assert not calls
    for receipt in (original, other):
        assert len(store.filed_revision(receipt["project_revision"])[1]) == 1


def test_only_the_selected_project_is_reserved_for_diagnostics(review, daily, monkeypatch):
    store, job, _ = review
    replay_day(job.id, FIRST)
    pid = store.create_project("Daily").project_id
    monkeypatch.setattr(scheduler, "scheduler_status", lambda: {"executable": True})
    assert preview(pid, "daily", explain=False)["project_id"] == pid


def test_backfill_cannot_use_today_or_a_running_job(review):
    from datetime import UTC, datetime
    from src.scheduled_research.models import JobStatus

    _, job, _ = review
    with pytest.raises(Invalid):
        replay_day(job.id, datetime.now(UTC).date())
    current = default_store().get(job.id)
    current.status = JobStatus.RUNNING
    assert default_store().update_current(current)
    with pytest.raises(Invalid):
        replay_day(job.id, FIRST)


def test_diagnostic_root_must_be_absolute_and_not_a_link(project, replay, tmp_path, monkeypatch):
    _, pid = project
    root, _ = replay
    link = tmp_path / "link"
    link.symlink_to(root, target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    for location in (str(link), root.name):
        monkeypatch.setenv("VIBE_NAUTILUS_ROOT", location)
        with pytest.raises(Invalid, match="发布目录"):
            preview(pid, SERIES, explain=False)


def test_manual_replay_and_gap_have_distinct_filing_metadata(project, daily, monkeypatch):
    from datetime import timedelta
    from src.nautilus_daily.exporter import register

    store, pid = project
    root, run, proof = daily
    monkeypatch.setattr(scheduler, "scheduler_status", lambda: {"executable": True})
    job = enable(preview(pid, "daily", explain=True))
    registry = run.parent / "registry"
    register(root, "daily", FIRST, registry, run, proof, exit_code=0, source="perp")
    publish(root, "daily", FIRST, registry=registry)
    complete = replay_day(job.id, FIRST)
    note, _ = store.filed_revision(complete["project_revision"])
    assert "历史补报" in note.content and note.completeness == "complete"
    missing = FIRST + timedelta(days=1)
    publish(root, "daily", missing, registry=registry)
    gap = replay_day(job.id, missing)
    partial, _ = store.filed_revision(gap["project_revision"])
    assert partial.completeness == "partial" and gap["outcome"] == "gap"
    assert default_store().get(job.id).run_history[:2] == [gap, complete]


def test_verified_previous_reference_with_card_like_digits_can_be_linked(project, monkeypatch):
    from src.projects import ids
    from src.projects.store import ProjectRefused

    store, pid = project
    # This note identity yields a legitimate digest beginning with 14 Luhn-valid digits.
    monkeypatch.setattr(ids, "new_id", lambda _: "note_00000000013a")
    first, _ = store.save_note(
        project_id=pid,
        subject="UTC",
        content="Daily review",
        data_as_of="2025-04-09",
        review_links=[],
        run_id="nautilus_foo",
        evidence=[{"kind": "nautilus_daily"}],
    )
    ref = first.filed_reference
    args = dict(
        note_id=first.note_id,
        prior_filing=ref,
        data_as_of=first.data_as_of,
        run_id="nautilus_next",
        review_links=[],
        evidence=[{"kind": "nautilus_daily", "previous": ref}],
    )
    revised, _ = store.save_note(content=f"前版 {ref}", **args)
    assert revised.evidence[0]["previous"] == ref and ref in revised.content
    with pytest.raises(ProjectRefused, match="card number"):
        store.save_note(content=f"前版 {ref} 4111111111111111", **args)


def test_restarted_schedule_recovers_filed_day_after_publication_removed(project, daily, monkeypatch):
    from datetime import UTC, datetime
    from src.nautilus_daily.exporter import register
    from src.nautilus_daily.service import scheduled

    store, pid = project
    root, run, proof = daily
    monkeypatch.setattr(scheduler, "scheduler_status", lambda: {"executable": True})
    now = datetime(2025, 4, 9, 0, 10, tzinfo=UTC)
    job = enable(preview(pid, "daily", explain=True, now=now), now=now)
    registry = run.parent / "registry"
    register(root, "daily", FIRST, registry, run, proof, exit_code=0, source="perp")
    published = publish(root, "daily", FIRST, registry=registry)
    scheduled(job, job.next_run_at)
    original = job.run_history[0]
    assert original["outcome"] == "review"
    # The process died before the scheduler committed the receipt and next due date.
    restarted = default_store().get(job.id)
    published.unlink()
    scheduled(restarted, restarted.next_run_at)
    assert restarted.run_history[0]["project_revision"] == original["project_revision"]
    assert len(store.list_notes(pid)) == 1
    assert replay_day(job.id, FIRST)["outcome"] == "failed"


def test_generic_session_with_similar_run_name_does_not_reserve_project(project):
    store, pid = project
    store.save_note(
        project_id=pid,
        subject="User research",
        content="Session notes",
        data_as_of=str(FIRST),
        review_links=[],
        run_id="nautilus_other",
        session_id="other_session",
        evidence=[],
    )
    assert preview(pid, SERIES, explain=False)["project_id"] == pid


@pytest.mark.parametrize("fault", ["truncated", "invalid_date", "read_error"])
def test_unreadable_summary_files_a_gap_without_contacting_model(review, monkeypatch, fault):
    from src.nautilus_daily import service

    store, job, path = review
    if fault == "truncated":
        path.write_bytes(b'{"revision":')
    elif fault == "invalid_date":
        write(path, dict(json.loads(path.read_bytes()), published_at="2025-04-31T00:10:00Z"))
    else:
        def unreadable(*args):
            raise OSError("disk read failed")

        monkeypatch.setattr(service, "read_day", unreadable)
    monkeypatch.setattr(report, "authorized_model", lambda: pytest.fail("unexpected paid call"))
    result = replay_day(job.id, FIRST)
    assert result["outcome"] == "gap" and result["error"]
    note, _ = store.filed_revision(result["project_revision"])
    assert "补报" in note.content and "净变动" not in note.content


@pytest.mark.parametrize("fault", ["previous", "truncated", "wrong_evidence"])
def test_wrong_revision_returned_during_correction_must_not_count_as_success(review, monkeypatch, fault):
    store, job, path = review
    first = replay_day(job.id, FIRST)
    note, _ = store.filed_revision(first["project_revision"])
    assert note.evidence[0]["generated_at"] and note.evidence[0]["generated_at"] in note.content
    original = json.loads(path.read_bytes())
    write(path.with_name("2.json"), dict(original, revision=2, supersedes=1, reason="更正事件", signals=2))
    save = store.save_note

    def wrong_result(**kwargs):
        if fault == "previous":
            return note, False
        if fault == "truncated":
            kwargs["content"] = kwargs["content"][:100]
        else:
            kwargs["evidence"] = list(note.evidence)
        return save(**kwargs)

    monkeypatch.setattr(store, "save_note", wrong_result)
    rejected = replay_day(job.id, FIRST)
    assert rejected["outcome"] == "failed" and "project_revision" not in rejected
    if fault != "previous":
        monkeypatch.setattr(store, "save_note", save)
        retry = replay_day(job.id, FIRST)
        assert retry["outcome"] == "failed" and "project_revision" not in retry
        assert len(store.revisions(note.note_id)) == 2


@pytest.mark.parametrize("mismatch", ["research_date", "job", "project_id"])
def test_recovery_rejects_misplaced_pending_report(review, monkeypatch, tmp_path, mismatch):
    from datetime import timedelta

    store, job, _ = review
    with monkeypatch.context() as fault:
        def interrupted(**kwargs):
            raise OSError("filing interrupted")

        fault.setattr(store, "save_note", interrupted)
        assert replay_day(job.id, FIRST)["outcome"] == "failed"
    directory = tmp_path / "home" / "scheduled_research" / "nautilus" / job.id
    path = directory / f"{FIRST}.json"
    if mismatch == "research_date":
        day = FIRST + timedelta(days=1)
        path.rename(directory / f"{day}.json")
    else:
        day = FIRST
        state = json.loads(path.read_bytes())
        state["pending"][mismatch] = "other"
        write(path, state)
    result = replay_day(job.id, day)
    assert result["outcome"] == "failed" and "project_revision" not in result
    assert not store.list_notes(job.project_id)


def test_missing_active_evidence_returns_failed_receipt_without_retrying_model(review, tmp_path, monkeypatch):
    store, job, _ = review
    original = replay_day(job.id, FIRST)
    cache = tmp_path / "home" / "scheduled_research" / "nautilus" / job.id / f"{FIRST}.json"
    state = json.loads(cache.read_bytes())
    state["active"] = "missing"
    write(cache, state)
    monkeypatch.setattr(report, "authorized_model", lambda: pytest.fail("unexpected paid call"))
    result = replay_day(job.id, FIRST)
    assert result["outcome"] == "failed" and "指纹" in result["error"]
    assert default_store().get(job.id).run_history[0] == result
    assert len(store.filed_revision(original["project_revision"])[1]) == 1


def test_supplement_requires_matching_project_and_facts_receipt(review, monkeypatch, tmp_path):
    store, job, _ = review
    original = replay_day(job.id, FIRST)
    other = enable(preview(store.create_project("Other").project_id, SERIES, explain=False))
    foreign = replay_day(other.id, FIRST)
    cache = tmp_path / "home" / "scheduled_research" / "nautilus" / job.id / f"{FIRST}.json"
    state = json.loads(cache.read_bytes())
    state["history"][-1]["outcome"] = "facts"
    monkeypatch.setattr(report, "authorized_model", lambda: pytest.fail("unexpected paid call"))
    for receipt, reason in [(foreign, "归档项目不一致"), (original, "归档任务不一致")]:
        state["history"][-1]["project_revision"] = receipt["project_revision"]
        write(cache, state)
        rejected = replay_day(job.id, FIRST, supplement=True)
        assert rejected["outcome"] == "failed" and rejected["error"] == reason


def test_unbound_and_external_delivery_tasks_cannot_file(review):
    store, job, _ = review
    jobs = default_store()
    current = jobs.get(job.id)
    current.delivery_channel = "email"
    assert jobs.update_current(current)
    assert replay_day(job.id, FIRST)["outcome"] == "failed"
    assert not store.list_notes(job.project_id)
    assert jobs.delete(job.id)
    with pytest.raises(Invalid, match="任务不可用"):
        replay_day(job.id, FIRST)
    job.executor_kind = "prompt"
    job.internal_callable = None
    jobs.create(job)
    with pytest.raises(Invalid, match="任务不可用"):
        replay_day(job.id, FIRST)


@pytest.mark.parametrize("change", ["dispatch", "replace"])
def test_backfill_rechecks_dispatch_after_waiting_for_the_writer(review, monkeypatch, change):
    from contextlib import contextmanager
    from src.nautilus_daily import service
    from src.scheduled_research.models import JobStatus

    store, job, _ = review
    jobs = default_store()
    lock = service.locked

    @contextmanager
    def changed_before_acquire(path):
        monkeypatch.setattr(service, "locked", lock)
        current = jobs.get(job.id)
        if change == "dispatch":
            current.status = JobStatus.RUNNING
            assert jobs.update_current(current)
        else:
            assert jobs.delete(job.id)
            current.created_at += 1
            jobs.create(current)
        with lock(path):
            yield

    monkeypatch.setattr(service, "locked", changed_before_acquire)
    with pytest.raises(Invalid, match="任务有变更"):
        replay_day(job.id, FIRST)
    assert not store.list_notes(job.project_id)
