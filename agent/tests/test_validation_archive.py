"""Sealed snapshots cannot be enumerated or fetched through the development catalog."""

import pytest

from src.config.evidence import evidence_settings, v2_paths
from src.evidence.store import EvidenceStore
from src.experiments.planning import inventory
from src.nautilus_daily.contract import Invalid
from src.projects.shared import get_store
from src.validations.vault import Vault
from .validation_market import publish, start


def test_inventory_hides_sealed_details_and_blocks_previous_publication(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBE_TRADING_HOME", str(tmp_path))
    monkeypatch.setenv("NAUTILUS_PATH", str(tmp_path / "v2"))
    if not (evidence_settings()[1] and v2_paths()[0]):
        pytest.skip("requires isolated PostgreSQL and independent v2")
    public = EvidenceStore(*evidence_settings())
    pid = get_store().create_project("Study").project_id
    other = get_store().create_project("Other").project_id
    vault = Vault(public, pid)
    keys = [publish(vault.store, pid, base, 1) for base in ("BTC", "ETH")]
    with pytest.raises(Invalid):
        vault.seal(keys, origin="")
    choice = vault.seal(keys, origin="新建隔离合成样例")
    assert list(vault.choices()) == [choice]
    assert set(choice) == {"id", "fingerprint", "start", "end"} and choice["start"] == start(1)
    assert not Vault(public, other).choices() and not inventory(public, pid)
    with pytest.raises(Invalid):
        public.get(pid, keys[0])
    assert not public.find(pid)
    batch = dict(
        project_id=pid, run_id="run_1", stage="rolling", fingerprint="fixed", roster=["BTC", "ETH"], windows=[choice]
    )
    vault.check(batch)
    other_key = publish(public, other, "ETH", 1)
    public.revoke(other, other_key)
    with pytest.raises(Invalid, match="暴露"):
        vault.reserve(batch)
    assert vault.registry.lookup("run_1") is None
