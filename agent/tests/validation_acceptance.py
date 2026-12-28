"""Isolated browser fixtures and independent audit of the P4 native ledgers."""

import json
import os
import sys
from pathlib import Path

from src.config.evidence import evidence_settings
from src.evidence.store import EvidenceStore
from src.validations.vault import Vault
from tests.validation_market import publish

CRITERIA = dict(
    development_end="2026-01-03",
    basis="原开发及历史复盘截至一月三日，无库外暴露",
    min_pairs=2,
    min_closed=2,
    final_min_pairs=2,
    final_min_closed=2,
    min_common_days=3,
    passing_windows=2,
    scenario_windows=3,
    recovery_minutes=3,
    recovery_required=True,
    observation_days=1,
    cutoff_minutes=303,
    min_return_pct="0",
    min_excess_pp="0.5",
    max_drawdown_pct="0.4",
    max_drop_pp="2",
    max_drawdown_increase_pp="2",
    regime_pct="2",
    parameter="volume",
    low="1.8",
    high="2.2",
    maker_bps="1",
    taker_bps="1",
    slippage_bps="2",
    regimes=dict(up=1, down=1, flat=1),
)


def prepare(directory: Path, store: EvidenceStore, project: str) -> None:
    vault = Vault(store, project)
    windows = []
    for window in range(1, 5):
        keys = [publish(vault.store, project, base, window) for base in ("BTC", "ETH")]
        assert not any(store.find(project, key=key) for key in keys)
        windows.append(vault.seal(keys, origin=f"隔离离线合成 · 第 {window} 窗"))
    data = dict(criteria=CRITERIA, windows=windows[:3], holdout=windows[-1])
    (directory / "p4.json").write_text(json.dumps(data))


if __name__ == "__main__":
    work = Path(sys.argv[1]).resolve()
    assert Path(os.environ["VIBE_TRADING_HOME"]).resolve() == work / "home"
    assert Path(os.environ["NAUTILUS_PATH"]).resolve() == work / "nautilus"
    context = json.loads((work / "context.json").read_bytes())
    prepare(work, EvidenceStore(*evidence_settings()), context["project_id"])
