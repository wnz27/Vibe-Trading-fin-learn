"""Immutable project proposals and explicit owner decisions."""

from typing import Any
from uuid import uuid4

from src.config.evidence import evidence_settings
from src.evidence.store import EvidenceStore
from src.nautilus_daily.contract import Invalid, digest, identifier, parse_record, require
from src.projects.files import locked, write_atomic
from src.projects.shared import get_store
from src.projects.store import canonical_json, idea_definition_sha256, now_iso

from . import execution, inputs, metrics, planning, report
from .research import note_reference, report_note


def _arms(market: dict) -> tuple[tuple[str, str], ...]:
    return tuple((arm, market["rules"]["base"] + "-" + arm) for arm in ("A", "B"))


def _outcome(result: dict) -> str:
    if len(result["comparisons"]) == 2:
        return "complete"
    return "incomplete" if result["paths"] else "failed"


class Experiment:
    """One project-local revision series. Writers serialize per experiment, readers never start work."""

    def __init__(self, project: str, key: str):
        self.projects = get_store()
        record = self.projects.get_project(project)
        if not record or record.status != "active":
            raise KeyError
        self.project = project
        self.key = identifier(key)
        self.store = EvidenceStore(*evidence_settings())
        self.root = self.store.root / "experiments" / project / key

    def _save(self, state: dict) -> None:
        write_atomic(self.root / f"{state['revision']}.json", canonical_json(state))

    def _read(self, revision: int | None = None) -> dict:
        if revision is None:
            revision = max((int(p.stem) for p in self.root.glob("[0-9]*.json")), default=0)
        path = self.root / f"{revision}.json"
        if not path.is_file():
            raise KeyError
        state = parse_record(path.read_bytes())
        require(
            state["fingerprint"] == digest(state["plan"])
            and state["plan"]["project_id"] == self.project
            and state["experiment_id"] == self.key
            and state["revision"] == revision,
            "方案版本校验失败",
        )
        if state.get("runs"):
            require("approval" in state, "缺少批准凭据")
        if "approval" in state:
            self._check_approval(state)
        return state

    def _check_approval(self, state: dict) -> None:
        approval = state["approval"]
        require(
            digest(approval) == state["freeze_id"]
            and approval["project_id"] == self.project
            and approval["experiment_id"] == self.key
            and approval["revision"] == state["revision"]
            and approval["fingerprint"] == state["fingerprint"]
            and approval["owner"] == "user"
            and approval["scope"] == "offline-development",
            "批准凭据不匹配",
        )

    def _access(self, plan: dict) -> None:
        project = self.projects.get_project(self.project)
        require(project and project.status == "active", "项目已失效")
        evidence = plan["evidence"]
        keys = {c["snapshot_id"] for c in evidence["support"] + evidence["against"] if c.get("snapshot_id")}
        require(inputs.source_view(self.store, self.project, plan["source"].copy()) == plan["source"], "原复盘已变更")
        for key in keys:
            self.store.get(self.project, key)
        for market in plan["markets"]:
            inputs.load(self.store, self.project, market, verify=False)

    def detail(self, revision: int | None = None, run_id: str | None = None) -> dict:
        """Resolve one exact revision and read only its authorized published result."""
        state = self._read(revision)
        self._access(state["plan"])
        return self._detail(state, run_id)

    def _detail(self, state: dict, run_id: str | None) -> dict:
        detail: dict = dict(state, paths={}, comparisons={}, progress={}, notes=[])
        runs = detail.pop("runs", [])
        if not runs and not run_id:
            return detail
        run = self._run(runs, run_id)
        detail.update({k: v for k, v in run.items() if k not in ("seals", "receipt")})
        if "receipt" in run:
            detail.update(self._published(state, run))
        return detail

    def _published(self, state: dict, run: dict) -> dict:
        publication = self.store.get(self.project, run["receipt"])
        links = publication["links"]
        require(
            publication["kind"] == "experiment"
            and links["version"] == 1
            and all(links[k] == run[k] for k in ("run_id", "status"))
            and links["experiment_id"] == self.key
            and all(links[k] == state[k] for k in ("revision", "fingerprint", "freeze_id"))
            and links.get("original_run_id") == run.get("original_run_id"),
            "实验回执不匹配",
        )
        note = report_note(self.project, links)
        (result,) = self.store.records(publication)
        require(_outcome(result) == run["status"], "实验状态与归档结果不匹配")
        return dict(result, report_revision=note.revision_id, report=note.content)

    @staticmethod
    def _run(runs: list, run_id: str | None) -> dict:
        if not run_id and runs:
            return runs[-1]
        for run in runs:
            if run["run_id"] == run_id:
                return run
        raise KeyError

    def listing(self) -> dict:
        """List available revisions and their independent runs in this project."""
        rows = []
        for path in self.root.parent.glob("exp_*"):
            experiment = Experiment(self.project, path.name)
            for record in path.glob("[0-9]*.json"):
                state = experiment._read(int(record.stem))
                for run in state.get("runs", [{}]):
                    record_summary = state | run
                    fields = (
                        "experiment_id",
                        "revision",
                        "question",
                        "status",
                        "created_at",
                        "run_id",
                        "original_run_id",
                    )
                    rows.append({k: record_summary[k] for k in fields if k in record_summary})
        return dict(
            experiments=sorted(rows, key=lambda x: x["created_at"], reverse=True),
            choices=planning.inventory(self.store, self.project),
        )

    def _append(self, plan: dict, idea, previous: dict | None = None) -> dict:
        plan.update(idea_id=idea.idea_id, definition=idea_definition_sha256(idea))
        fingerprint = digest(plan)
        revision = previous["revision"] + 1 if previous else 1
        stamp = now_iso()
        note, _ = self.projects.save_note(
            project_id=self.project,
            source="user",
            subject=f"P3 · {note_reference(self.key)}",
            content=f"#{revision} {plan['question']}\n\n{plan['hypothesis']}\n\n{plan['criteria']}\n\n"
            f"{plan['reason']}\n\n{canonical_json(plan['parameters'])}\n\n{note_reference(fingerprint)}",
            note_id=previous["note_id"] if previous else None,
            idea_id=idea.idea_id,
            data_as_of=stamp,
        )
        self._save(
            dict(
                experiment_id=self.key,
                idea_id=idea.idea_id,
                question=plan["question"],
                revision=revision,
                note_id=note.note_id,
                plan_revision=note.revision_id,
                fingerprint=fingerprint,
                status="draft",
                created_at=stamp,
                plan=plan,
            )
        )
        return self.detail(revision)

    def draft(self, question: str, **options: Any) -> dict:
        """Create a hypothesis and first revision without executable artifacts."""
        plan = planning.proposal(self.store, self.project, question, **options)
        with locked(self.root / ".lock"):
            idea = self.projects.create_idea(
                self.project,
                kind="hypothesis",
                source="user",
                title=plan["question"][:180],
                thesis=planning.HYPOTHESIS,
                invalidation_notes=planning.CRITERIA,
                instruments=["BTC-USDT-SWAP.OKX", "ETH-USDT-SWAP.OKX"],
            )
            return self._append(plan, idea)

    def _current(self, revision: int, fingerprint: str) -> dict:
        state = self._read()
        require(state["revision"] == revision and state["fingerprint"] == fingerprint, "方案已变更，请重新核对")
        require(state["status"] != "discarded", "方案已放弃")
        return state

    def revise(self, revision: int, fingerprint: str, **changes: Any) -> dict:
        """Append a fresh draft, invalidating earlier approvals for the new revision."""
        with locked(self.root / ".lock"):
            state = self._current(revision, fingerprint)
            plan = planning.proposal(self.store, self.project, prior=state["plan"], **changes)
            return self._append(plan, self.projects.get_idea(state["idea_id"]), state)

    def discard(self, revision: int, fingerprint: str) -> dict:
        """Withdraw the current unapproved draft."""
        with locked(self.root / ".lock"):
            state = self._current(revision, fingerprint)
            require(state["status"] == "draft", "仅可放弃草案")
            self._save(dict(state, status="discarded"))
            return self.detail(revision)

    def confirm(self, revision: int, fingerprint: str) -> dict:
        """Approve the current version once, or recover its original run."""
        with locked(self.root / ".lock"):
            state = self._current(revision, fingerprint)
            if state.get("runs"):
                run = state["runs"][0]
                if "receipt" not in run:
                    return self._archive(state, run, None)
                return self.detail(revision, run["run_id"])
            require("approval" not in state, "策略生成中断，请新建修订确认")
            plan = state["plan"]
            require(not plan["issues"], "请先解决方案中的缺项")
            idea = self.projects.get_idea(state["idea_id"])
            note = self.projects.latest_revision(state["note_id"])
            require(
                idea
                and idea.project_id == self.project
                and idea_definition_sha256(idea) == plan["definition"]
                and note
                and note.revision_id == state["plan_revision"]
                and note.content.endswith((fingerprint, note_reference(fingerprint))),
                "假设或方案修订已变更",
            )
            self._access(plan)
            execution.validate(self.store, self.project, plan)
            approval = dict(
                owner="user",
                approved_at=now_iso(),
                project_id=self.project,
                revision=revision,
                fingerprint=fingerprint,
                scope="offline-development",
                experiment_id=self.key,
            )
            state.update(approval=approval, freeze_id=digest(approval), runs=[], status="failed")
            self._save(state)
            execution.strategy(self.root / state["freeze_id"], plan, generate=True)
            return self._execute(state)

    def _execute(self, state: dict, original: dict | None = None) -> dict:
        run_id = "run_" + uuid4().hex
        folder = self.root / run_id
        folder.mkdir(mode=0o700)
        run: dict = dict(
            run_id=run_id,
            created_at=now_iso(),
            status="running",
            seals={},
            notes=[],
            progress={key: "pending" for market in state["plan"]["markets"] for _, key in _arms(market)},
        )
        if original:
            run["original_run_id"] = original["run_id"]
        state["runs"].append(run)
        state["status"] = "running"
        self._save(state)
        for market in state["plan"]["markets"]:
            for arm, key in _arms(market):
                if market["gaps"]:
                    run["progress"][key] = " · ".join(market["gaps"])
                    continue
                run["progress"][key] = "running"
                self._save(state)
                try:
                    run["seals"][key] = execution.run_path(self.store, self.project, state, market, arm, folder / key)
                    run["progress"][key] = "verified"
                except Invalid as exc:
                    run["progress"][key] = str(exc)
                except (ValueError, OSError, KeyError, TypeError, ArithmeticError):
                    run["progress"][key] = "独立回放或回执校验失败"
                self._save(state)
        return self._archive(state, run, original)

    def _sealed_path(self, state: dict, run: dict, market: dict, arm: str, key: str) -> dict | None:
        if key not in run["seals"]:
            if run["progress"][key] in ("running", "pending"):
                run["progress"][key] = "执行中断，缺少已核验回执"
            return None
        try:
            path, _ = execution.path_result(self.root / run["run_id"] / key, state, market, arm, seal=run["seals"][key])
        except (ValueError, OSError, KeyError, TypeError, ArithmeticError):
            run["progress"][key] = "路径结束凭据或账本损坏"
            return None
        return dict(path, run_id=run["run_id"], path_id=key, freeze_id=state["freeze_id"])

    def _collect(self, state: dict, run: dict) -> dict:
        paths: dict = {}
        comparisons: dict = {}
        for market in state["plan"]["markets"]:
            base = market["rules"]["base"]
            for arm, key in _arms(market):
                if path := self._sealed_path(state, run, market, arm, key):
                    paths[key] = path
            if base + "-A" in paths and base + "-B" in paths:
                try:
                    comparisons[base] = metrics.compare(paths[base + "-A"], paths[base + "-B"])
                except Invalid as exc:
                    run["progress"][base] = str(exc)
        result = dict(
            paths=paths,
            comparisons=comparisons,
            strategy=execution.strategy(self.root / state["freeze_id"], state["plan"], generate=False),
        )
        run["status"] = _outcome(result)
        return result

    def _archive(self, state: dict, run: dict, original: dict | None) -> dict:
        self._access(state["plan"])
        existing = self.store.find(self.project, kind="experiment", link=dict(run_id=run["run_id"]))
        if existing:
            require(len(existing) == 1, "存在重复回执")
            receipt = existing[0]
            run["receipt"] = receipt["id"]
            state["status"] = run["status"] = receipt["links"]["status"]
            # Validate the complete publication, report and payload before acknowledging recovery.
            detail = self._detail(state, run["run_id"])
            self._save(state)
            return detail
        result = self._collect(state, run)
        if original:
            run["difference"] = execution.compare_archives(
                self.root / original["run_id"], self.root / run["run_id"], original, result
            )
        outcome = run["status"]
        state["status"] = run["status"] = "incomplete"
        self._save(state)
        state["status"] = run["status"] = outcome
        run["receipt"] = report.publish(self.store, state, run, result)
        self._save(state)
        return self.detail(state["revision"], run["run_id"])

    def apply_run_action(self, action: str, revision: int, fingerprint: str, run_id: str, **note: Any) -> dict:
        """Apply an explicit action to one version and one existing run."""
        with locked(self.root / ".lock"):
            state = self._read(revision)
            require(fingerprint == state["fingerprint"] and "runs" in state, "未批准的方案")
            run = self._run(state["runs"], run_id)
            if action == "restore" and "receipt" not in run:
                original = self.detail(revision, run["original_run_id"]) if "original_run_id" in run else None
                return self._archive(state, run, original)
            detail = self.detail(revision, run_id)
            if action == "restore":
                return detail
            if action == "notes":
                return self._note(state, run, detail, note)
            require(action == "reproduce" and run["status"] == "complete" and "receipt" in run, "仅完整归档可以复现")
            return self._reproduce(state, run, detail)

    def _reproduce(self, state: dict, run: dict, detail: dict) -> dict:
        self._verify_original(state, run)
        return self._execute(state, detail)

    def _verify_original(self, state: dict, run: dict) -> None:
        run_id = run["run_id"]
        execution.validate(self.store, self.project, state["plan"])
        execution.strategy(self.root / state["freeze_id"], state["plan"], generate=False)
        for market in state["plan"]["markets"]:
            for arm, key in _arms(market):
                try:
                    execution.path_result(self.root / run_id / key, state, market, arm, seal=run["seals"][key])
                except (ValueError, OSError, KeyError, TypeError, ArithmeticError):
                    raise Invalid(f"{key} · {run_id} 原始账本或结束凭据损坏") from None

    def validation_source(self, revision: int, run_id: str, report_revision: str) -> dict:
        """Resolve a complete, unchanged P3 archive without reproducing or approving anything."""
        state = self._read(revision)
        plan = state["plan"]
        self._access(plan)
        run = self._run(state.get("runs", []), run_id)
        require(run["status"] == "complete" and "receipt" in run, "原实验不完整或缺少回执")
        detail = self._detail(state, run_id)
        require(detail["report_revision"] == report_revision, "原报告修订不匹配")
        idea = self.projects.get_idea(state["idea_id"])
        require(
            idea and idea.project_id == self.project and idea_definition_sha256(idea) == plan["definition"],
            "原假设定义已变更",
        )
        require(not any(r.get("difference") for r in state["runs"]), "原实验存在未解决的复现差异")
        self._verify_original(state, run)
        for key, path in detail["paths"].items():
            result = parse_record((self.root / run_id / key / "result.json").read_bytes())
            require(
                dict(result, run_id=run_id, path_id=key, freeze_id=state["freeze_id"]) == path, "原始路径与发布回执不符"
            )
        require(set(detail["paths"]) == set(run["seals"]) == {"BTC-A", "BTC-B", "ETH-A", "ETH-B"}, "缺少原始路径")
        detail["reproduced"] = any(
            r.get("original_run_id") and r["status"] == "complete" and r.get("difference", True) is None
            for r in state["runs"]
        )
        return detail

    def _note(self, state: dict, run: dict, detail: dict, note: dict) -> dict:
        run_id = run["run_id"]
        path = detail["paths"].get(note["path_id"])
        seq = note["sequence"]
        require(
            path and 1 <= seq <= len(path["events"]) and path["events"][seq - 1]["sequence"] == seq,
            "找不到对应的原始事件",
        )
        content = planning.public_text(note["text"])
        saved, _ = self.projects.save_note(
            project_id=self.project,
            subject="P3 · 复核 " + run_id,
            source="user",
            content=content,
            idea_id=state["idea_id"],
            data_as_of=now_iso(),
            evidence=[
                dict(
                    run_id=run_id,
                    path_id=note["path_id"],
                    sequence=seq,
                    report_revision=detail["report_revision"],
                )
            ],
        )
        run["notes"].append(dict(note, run_id=run_id, note_revision=saved.revision_id))
        self._save(state)
        return self.detail(state["revision"], run_id)

    def bars(self, run_id: str, instrument: str) -> dict:
        """Read the exact trade series used by an archived path."""
        for file in self.root.glob("[0-9]*.json"):
            state = self._read(int(file.stem))
            if not any(r["run_id"] == run_id for r in state.get("runs", [])):
                continue
            detail = self.detail(state["revision"], run_id)
            require(any(p["instrument"] == instrument for p in detail["paths"].values()), "缺少对应路径")
            market = next(m for m in state["plan"]["markets"] if m["instrument"] == instrument)
            trade = next(i for i in market["inputs"] if i["purpose"] == "trade")
            result = self.store.read_market(
                self.project, trade["snapshot_id"], trade["start"], trade["end"], trade["end"]
            )
            require(not result["gaps"] and not result.get("engine_error"), "成交线与引擎实收凭据不一致")
            return {k: result[k] for k in ("bars", "instrument", "series", "snapshot_id", "gaps")}
        raise KeyError


def create(project: str, **options: Any) -> dict:
    """Start an isolated project experiment with no execution authority."""
    return Experiment(project, "exp_" + uuid4().hex[:16]).draft(**options)
