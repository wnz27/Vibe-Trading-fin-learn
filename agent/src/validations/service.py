"""Immutable review revisions and explicit, project-scoped owner decisions."""

from src.config.evidence import evidence_settings
from src.evidence.store import EvidenceStore
from src.evidence.index import Unavailable
from src.experiments.planning import public_text
from src.nautilus_daily.contract import Invalid, digest, identifier, parse_record, require
from src.projects.files import locked, write_atomic
from src.projects.shared import get_store
from src.projects.store import canonical_json, now_iso
from . import execution, planning, publication
from .vault import Vault, BASES


def _run_id(state: dict, stage: str) -> str:
    return "run_" + digest(dict(fingerprint=state["fingerprint"], stage=stage))[:32]


def _attach(state: dict, entry: dict) -> dict:
    stage = entry["stage"]
    batch = {k: v for k, v in entry.items() if k not in ("access", "registered_at")}
    require(
        entry["fingerprint"] == state["fingerprint"]
        and entry["project_id"] == state["project_id"]
        and entry["validation_id"] == state["validation_id"]
        and entry["revision"] == state["revision"]
        and entry["run_id"] == _run_id(state, stage),
        "登记身份不符",
    )
    run = dict(entry, batch=batch, registration=digest(dict(entry, access=[])), seals={})
    state.setdefault("runs", {})[stage] = run
    state["approval" if stage == "rolling" else "final_approval"] = entry["approval"]
    state["status"] = "running"
    return run


class Validation:
    """One immutable sequence of protocols, with separate mutable eligibility decisions."""

    def __init__(self, project: str, key: str):
        current = get_store().get_project(project)
        if not current or current.status != "active":
            raise KeyError
        self.project = project
        self.key = identifier(key)
        self.store = EvidenceStore(*evidence_settings())
        self.vault = Vault(self.store, project)
        self.root = self.store.root / "validations" / project / key
        self.lock = self.root / ".lock"

    def _save(self, state: dict) -> None:
        write_atomic(self.root / f"{state['revision']}.json", canonical_json(dict(state=state, seal=digest(state))))

    def _read(self, revision: int | None = None) -> dict:
        if revision is None:
            revision = max((int(f.stem) for f in self.root.glob("[0-9]*.json")), default=0)
        path = self.root / f"{revision}.json"
        if not path.is_file():
            raise KeyError
        record = parse_record(path.read_bytes())
        state = record["state"]
        require(
            digest(state) == record["seal"]
            and state["project_id"] == self.project
            and state["validation_id"] == self.key
            and state["revision"] == revision,
            "评审修订已损坏",
        )
        # A crash can leave the durable claim one write ahead of the project file.
        if state["status"] in ("draft", "waiting"):
            stage = "rolling" if state["status"] == "draft" else "final"
            entry = self.vault.registry.lookup(_run_id(state, stage))
            if entry:
                _attach(state, entry)
        return state

    def _selected(self, revision: int, fingerprint: str, *, current=True) -> dict:
        state = self._read(None if current else revision)
        require(state["revision"] == revision and state["fingerprint"] == fingerprint, "标准修订已变更")
        return state

    def _append(
        self, origin: dict, revision: int, floor: str, criteria: dict, windows: list, holdout: dict | None, reason: str
    ) -> dict:
        floor = max(floor, self.vault.development_end())
        plan = dict(
            **origin,
            project_id=self.project,
            validation_id=self.key,
            revision=revision,
            created_at=now_iso(),
            validator=planning.version(),
            reason=reason,
            criteria=criteria,
            windows=windows,
            holdout=holdout,
            exposure_end=floor,
        )
        issues = planning.issues(criteria, windows, holdout, origin["source"], floor)
        if not issues:
            try:
                self._preflight(windows + [holdout], origin["rules"])
            except Invalid as exc:
                issues.append(str(exc))
        state: dict = dict(
            plan, fingerprint=digest(plan), issues=issues, status="draft", roster=[], notes=[], qualifications={}
        )
        self._save(state)
        return self._view(state)

    def _preflight(self, choices: list, rules: dict) -> None:
        self.vault.check(dict(windows=choices, roster=list(BASES)))
        for choice in choices:
            markets = self.vault.markets(choice)
            require(all(markets[b]["rules"] == rules[b] for b in BASES), "合约规则与原实验不一致")

    def start(self, ref: dict) -> dict:
        origin = planning.origin(self.project, ref)
        return self._append(origin, 1, origin["source"]["development_end"], {}, [], None, "")

    def revise(self, revision: int, fingerprint: str, reason: str, criteria: dict, windows: list, holdout: str) -> dict:
        with locked(self.lock):
            old = self._selected(revision, fingerprint)
            require(old["status"] not in ("running", "publishing"), "请先核对原运行")
            origin = planning.origin(self.project, old["source"])
            choices = {c["id"]: c for c in self.vault.choices()}
            floor = old["exposure_end"]
            if old.get("approval"):
                used = [*old["windows"], *([old["holdout"]] if old.get("final_approval") else [])]
                floor = max(floor, planning.last_day(used[-1]["end"]), old["criteria"]["development_end"])
            return self._append(
                origin,
                revision + 1,
                floor,
                criteria,
                [choices[key] for key in windows],
                choices[holdout] if holdout else None,
                public_text(reason),
            )

    def _view(self, state: dict) -> dict:
        for stage, run in state.get("runs", {}).items():
            if run.get("receipt"):
                publication.verify(self.vault, state, stage)
        view = {k: v for k, v in state.items() if k not in ("rules", "runs")}
        fields = ("run_id", "registered_at", "access", "receipt", "report_revision")
        view["stages"] = {
            stage: {k: run[k] for k in fields if k in run} for stage, run in state.get("runs", {}).items()
        }
        if state["status"] == "publishing":
            view.pop("final" if "final_approval" in state else "rolling", None)
        if state["status"] == "complete":
            view["qualifications"] = self._visible_qualifications(state)
        return view

    def detail(self, revision: int | None = None) -> dict:
        return self._view(self._read(revision))

    def listing(self, snapshot_id: str | None) -> dict:
        rows = []
        matches = None
        if snapshot_id:
            matches = {
                (i["links"]["validation_id"], i["links"]["revision"])
                for version in self.vault.lineage(snapshot_id)
                for i in self.store.find(self.project, kind="validation", link={"snapshots": [version]})
            }
        for path in self.root.parent.glob("val_*/[0-9]*.json"):
            key, rev = path.parent.name, int(path.stem)
            if matches is not None and (key, rev) not in matches:
                continue
            state = Validation(self.project, key)._read(rev)
            if any(
                run.get("receipt") and not self.store.find(self.project, kind="validation", key=run["receipt"])
                for run in state.get("runs", {}).values()
            ):
                continue
            fields = (
                "validation_id",
                "revision",
                "fingerprint",
                "created_at",
                "reason",
                "question",
                "report_revision",
                "verdicts",
                "status",
            )
            rows.append(
                dict({k: state[k] for k in fields if k in state}, experiment_id=state["source"]["experiment_id"])
            )
        return dict(validations=sorted(rows, key=lambda r: r["created_at"], reverse=True), choices=self.vault.choices())

    def confirm(self, revision: int, fingerprint: str) -> dict:
        """Spend the rolling windows once. Repeated approvals only read the original run."""
        with locked(self.lock):
            state = self._selected(revision, fingerprint)
            if "approval" in state:
                return self._view(state)
            require(state["status"] == "draft" and not state["issues"], "请补全评审条件")
            planning.validate_origin(state)
            self._preflight([*state["windows"], state["holdout"]], state["rules"])
            return self._execute(state, "rolling", list(BASES), state["windows"])

    def final(self, revision: int, fingerprint: str, roster: list, lock_id: str) -> dict:
        """Lock the exact passing set. Reservation consumes the holdout before its first read."""
        with locked(self.lock):
            state = self._selected(revision, fingerprint)
            require(
                roster and roster == state["roster"] and lock_id == state.get("lock_id"), "名单、版本或留出锁定不符"
            )
            if "final_approval" in state:
                return self._view(state)
            require(state["status"] == "waiting", "无待确认名单")
            planning.validate_origin(state)
            self._verify(state, "rolling")
            require(roster == [b for b in BASES if state["rolling"]["verdicts"][b] == "pass"], "名单与初筛不符")
            return self._execute(state, "final", roster, [state["holdout"]])

    def _execute(self, state: dict, stage: str, roster: list, windows: list) -> dict:
        approval = dict(
            owner="user",
            approved_at=now_iso(),
            project_id=self.project,
            validation_id=self.key,
            revision=state["revision"],
            fingerprint=state["fingerprint"],
            stage=stage,
        )
        if stage == "final":
            approval.update(lock_id=state["lock_id"], roster=roster)
        batch = dict(
            project_id=self.project,
            validation_id=self.key,
            revision=state["revision"],
            stage=stage,
            run_id=_run_id(state, stage),
            roster=roster,
            windows=windows,
            development_end=state["criteria"]["development_end"],
            approval=approval,
            fingerprint=state["fingerprint"],
        )
        run = _attach(state, self.vault.reserve(batch))
        self._save(state)
        try:
            state[stage] = execution.evaluate(self.root, self.vault, state, stage, execute=True)
        except (OSError, KeyError, ValueError, TypeError, ArithmeticError, Unavailable) as exc:
            run["error"] = str(exc) if isinstance(exc, Invalid) else "执行中断或账本无法核验，已登记区间不可复用"
        state["status"] = "publishing"
        self._save(state)
        return self._publish(state, stage)

    def _publish(self, state: dict, stage: str) -> dict:
        run = state["runs"][stage]
        publication.publish(self.vault, state, stage)
        if "error" in run:
            state.update(status="failed", error=run["error"], verdicts=dict.fromkeys(run["roster"], "invalid"))
        elif stage == "rolling":
            verdicts = state[stage]["verdicts"]
            roster = [b for b in BASES if verdicts[b] == "pass"]
            state.update(roster=roster, status="waiting" if roster else "screened", verdicts=verdicts)
            if roster:
                state["lock_id"] = digest(
                    dict(
                        fingerprint=state["fingerprint"],
                        receipt=state["receipt"],
                        roster=roster,
                        identities=state["identities"],
                        holdout=state["holdout"],
                    )
                )
        else:
            verdicts = state[stage]["verdicts"]
            state["verdicts"].update(verdicts)
            state["status"] = "complete"
            self._issue(state)
        self._save(state)
        return self._view(state)

    def _verify(self, state: dict, stage: str) -> None:
        publication.verify(self.vault, state, stage)
        review = execution.evaluate(self.root, self.vault, state, stage, execute=False)
        require(review == state[stage], "评审与原始账本不符")

    def replay(self, revision: int, window: str, scenario: str, base: str) -> dict:
        state = self._read(revision)
        stage = "final" if state["holdout"] and state["holdout"]["id"] == window else "rolling"
        require(state.get("runs", {}).get(stage, {}).get("receipt"), "未发布该阶段")
        publication.verify(self.vault, state, stage)
        return execution.replay(self.root, self.vault, state, stage, window, scenario, base)

    def action(self, revision: int, fingerprint: str, action: str, text: str = "") -> dict:
        with locked(self.lock):
            state = self._selected(revision, fingerprint, current=action == "discard")
            if action == "notes":
                require(state.get("receipt"), "没有已发布评审")
                state["notes"].append(dict(time=now_iso(), text=public_text(text)))
            elif action == "discard":
                require(state["status"] in ("draft", "waiting"), "已登记的运行不可放弃")
                state.update(status="discarded", roster=[])
            elif action == "restore":
                if state["status"] not in ("publishing", "running"):
                    return self._view(state)
                stage = "final" if "final_approval" in state else "rolling"
                run = state["runs"][stage]
                if state["status"] == "running":
                    run["error"] = "执行中断，登记仍有效，不能重跑"
                    entry = self.vault.registry.lookup(run["run_id"])
                    if entry is None:
                        raise Invalid("登记历史缺失，无法恢复")
                    run["access"] = entry["access"]
                if "error" not in run:
                    planning.validate_origin(state)
                    if stage == "final":
                        self._verify(state, "rolling")
                    require(
                        execution.evaluate(self.root, self.vault, state, stage, execute=False) == state[stage],
                        "原产物已损坏，不能恢复发布",
                    )
                return self._publish(state, stage)
            self._save(state)
            return self._view(state)

    def _save_qualifications(self, state: dict, records: dict) -> None:
        data = dict(receipt=state["receipt"], project=self.project, records=records)
        write_atomic(self.root / "qualifications" / state["receipt"], canonical_json(dict(data, seal=digest(data))))

    def _qualifications(self, state: dict) -> dict:
        data = parse_record((self.root / "qualifications" / state["receipt"]).read_bytes())
        seal = data.pop("seal")
        require(
            digest(data) == seal and data["receipt"] == state["receipt"] and data["project"] == self.project,
            "资格状态无法核验",
        )
        return data["records"]

    def _visible_qualifications(self, state: dict) -> dict:
        try:
            return self._qualifications(state)
        except (OSError, Invalid, KeyError, TypeError):
            # The signed report remains readable independently of current admission.
            return {
                base: dict(status="unknown", history=[])
                for base, verdict in state["final"]["verdicts"].items()
                if verdict == "pass"
            }

    def _issue(self, state: dict) -> None:
        if (self.root / "qualifications" / state["receipt"]).exists():
            self._qualifications(state)
            return
        records = {}
        for base, verdict in state["final"]["verdicts"].items():
            if verdict == "pass" and state["rolling"]["verdicts"][base] == "pass":
                history = [
                    dict(owner="system", time=now_iso(), reason="两阶段全部必需条件通过", before="none", after="active")
                ]
                records[base] = dict(status="active", history=history)
        self._save_qualifications(state, records)

    def _eligible(self, state: dict, base: str) -> None:
        require(
            state["status"] == "complete"
            and state["receipt"] == state["runs"]["final"]["receipt"]
            and state["report_revision"] == state["runs"]["final"]["report_revision"]
            and base in state["roster"],
            "无对应回执或资格",
        )
        planning.validate_origin(state)
        for stage in ("rolling", "final"):
            require(state[stage]["verdicts"][base] == "pass", "未通过必需条件")
            self._verify(state, stage)

    def change(self, revision: int, fingerprint: str, base: str, action: str, reason: str) -> dict:
        with locked(self.lock):
            state = self._selected(revision, fingerprint, current=False)
            require(state["status"] == "complete", "尚无资格")
            records = self._qualifications(state)
            require(base in records, "该合约无资格")
            record = records[base]
            before = record["status"]
            transitions = {
                "active": {"suspend": "suspended", "revoke": "revoked"},
                "suspended": {"resume": "active", "revoke": "revoked"},
            }
            after = transitions.get(before, {}).get(action)
            require(after, "不允许更改当前资格状态")
            if action == "resume":
                self._eligible(state, base)
            record["history"].append(
                dict(owner="user", time=now_iso(), reason=public_text(reason), before=before, after=after)
            )
            record["status"] = after
            self._save_qualifications(state, records)
            return self._view(state)

    def check(self, revision: int, receipt: str, **identity: str) -> dict:
        result = dict(allowed=False, status="unknown", reason="资格或凭据无法核验")
        try:
            with locked(self.lock):
                state = self._read(revision)
                require(state["status"] == "complete" and state["receipt"] == receipt, "无对应验证回执")
                result.update(report_revision=state["report_revision"])
                base = identity["instrument"].split("-")[0]
                require(identity == state["identities"].get(base), "合约、策略版本、路径或风控假设不符")
                record = self._qualifications(state).get(base)
                result["status"] = record["status"] if record else "none"
                if not record:
                    raise Invalid("该版本没有模拟资格")
                require(record["status"] == "active", "资格已暂缓" if record["status"] == "suspended" else "资格已撤回")
                self._eligible(state, base)
                result.update(allowed=True, reason="当前精确版本核验通过，仅限独立模拟")
        except Invalid as exc:
            result.update(reason=str(exc))
        except (KeyError, TypeError, ValueError, OSError, ArithmeticError, Unavailable):
            pass
        return result
