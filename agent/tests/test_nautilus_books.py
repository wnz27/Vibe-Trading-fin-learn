"""OKX daily order book archives are self-contained snapshots plus changes."""

import io
import json
import tarfile
from datetime import date
from urllib.error import HTTPError

import pytest

from src.nautilus_daily import okx, okx_daily
from src.nautilus_daily.contract import Invalid

DAY = date(2026, 12, 25)
START = 1798156800000
NAME = "BTC-USDT-SWAP-L2orderbook-5000lv-2026-12-25"


def row(offset, action="snapshot", **values):
    item = dict(instId="BTC-USDT-SWAP", action=action, ts=str(START + offset),
                bids=[["99", "2", "1"], ["98", "1", "1"]], asks=[["100", "1", "1"]])
    return json.dumps(dict(item, **values)).encode() + b"\n"


def archive(*rows, name=NAME):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        info = tarfile.TarInfo(name + ".data")
        data = b"".join(rows)
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    stream.seek(0)
    return stream


def test_official_snapshots_and_first_update_after_exact_hour(monkeypatch):
    from src.nautilus_daily import okx_books

    def download(url, output):
        assert url == f"https://static.okx.com/cdn/okx/match/orderbook/pro/L2/5000lv/daily/20261225/{NAME}.tar.gz"
        source = archive(
            row(0), row(1000, "update", bids=[["99.0", "0", "0"]], asks=[["99.2", "5", "1"]]),
            row(2000, "update"), row(900000), row(okx.HOUR + 1), row(okx.HOUR + 4000, bids=[]),
            row(2 * okx.HOUR + 59999), row(3 * okx.HOUR + 60000), row(4 * okx.HOUR + 100, "update"),
        )

        output.write(source.read())
        output.seek(0)

    monkeypatch.setattr(okx_books, "_download", download)
    assert okx_books.history(DAY) == {
        str(START): [START + 1000, "98", "99.2", "OKX"],
        str(START + okx.HOUR): [START + okx.HOUR + 1, "99", "100", "OKX"],
        str(START + 2 * okx.HOUR): [START + 2 * okx.HOUR + 59999, "99", "100", "OKX"],
    }


@pytest.mark.parametrize("bad", [
    archive(row(1), name="wrong"), archive(row(1, instId="ETH-USDT-SWAP")), archive(row(-1)),
    archive(row(okx.DAY)), archive(row(1, bids=[])), archive(row(1, bids=[["0", "1"]])),
    archive(row(1, asks=[["99", "1"]])), archive(row(1, asks=[["100.05", "1"]])),
    archive(row(1, asks=[["100", "-1"]])), archive(row(0), row(2500, "update")),
])
def test_invalid_archive_is_not_a_quote(monkeypatch, bad):
    from src.nautilus_daily import okx_books

    monkeypatch.setattr(okx_books, "TemporaryFile", lambda: bad)
    monkeypatch.setattr(okx_books, "_download", lambda *args: None)
    with pytest.raises(Invalid):
        okx_books.history(DAY)


def test_prepare_fills_only_missing_hours_and_keeps_full_day_separate(tmp_path, monkeypatch):
    from src.nautilus_daily import okx_books
    from src.nautilus_daily.contract import DAY as step

    calls = []

    def history(day, *, opening):
        calls.append((day, opening))
        first = START + (day - DAY).days * okx.DAY
        return {str(t): [t + 9, "100", "101", "OKX"] for t in range(first, first + okx.DAY, okx.HOUR)}

    monkeypatch.setattr(okx_books, "history", history)
    monkeypatch.setattr(okx, "snapshot", lambda day, first, **kw: {"day": str(day)})
    saved = [START + okx.HOUR + 10, "98", "99", "OKX"]
    (tmp_path / "quotes").mkdir()
    (tmp_path / "quotes" / f"{START + okx.HOUR}.json").write_text(json.dumps({"quote": saved}))
    for day in (DAY, DAY, DAY + step):
        okx_daily._prepare(tmp_path, day, DAY)
        data = json.loads((tmp_path / "market" / f"{day}.json").read_bytes())
        assert len(data["quotes"]) == 24
    assert calls == [(DAY, False), (DAY + step, True), (DAY + step, False), (DAY + 2 * step, True)]
    original = json.loads((tmp_path / "market" / f"{DAY}.json").read_bytes())
    assert original["quotes"][str(START + okx.HOUR)] == saved
    assert str(START) not in original["quotes"]
    assert original["quotes"][str(START + okx.DAY)] == [START + okx.DAY + 9, "100", "101", "OKX"]


def test_no_eligible_book_does_not_seal_or_consume_attempt(tmp_path, monkeypatch):
    from src.nautilus_daily import okx_books

    def unavailable(day, **kw):
        raise HTTPError("archive", 404, "pending", {}, None)

    monkeypatch.setattr(okx_books, "history", unavailable)
    monkeypatch.setattr(okx, "snapshot", lambda day, first, **kw: {"day": str(day)})
    monkeypatch.setattr(okx_daily, "_decisions", lambda *args: [START + okx.DAY], raising=False)
    with pytest.raises(Invalid, match="盘口"):
        okx_daily._prepare(tmp_path, DAY, DAY)
    assert not (tmp_path / "market" / f"{DAY}.json").exists()
    monkeypatch.setattr(okx_daily, "_decisions", lambda *args: [], raising=False)
    okx_daily._prepare(tmp_path, DAY, DAY)
    assert json.loads((tmp_path / "market" / f"{DAY}.json").read_bytes())["quotes"] == {}


def test_late_mark_cannot_be_frozen_as_on_time_by_the_daily_retry(tmp_path, monkeypatch):
    from src.nautilus_daily import okx_books
    from tests import evidence_daily_sample as sample

    def feed(endpoint, **params):
        rows = sample._feed(endpoint, **params)
        if "history-mark" in endpoint and params["after"] == sample.BEGIN + okx.DAY:
            rows[0][-1] = confirmed
        return rows

    okx_daily.register_instrument(tmp_path, okx.definition(sample.FILTERS))
    monkeypatch.setattr(okx_books, "history", sample._books)
    monkeypatch.setattr(okx, "fetch", feed)
    confirmed = "0"
    with pytest.raises(Invalid, match="未确认"):
        okx_daily._prepare(tmp_path, sample.FIRST, sample.FIRST)
    confirmed = "1"
    with pytest.raises(Invalid, match="迟到"):
        okx_daily._prepare(tmp_path, sample.FIRST, sample.FIRST)
    assert not (tmp_path / "market" / f"{sample.FIRST}.json").exists()


def test_exact_update_limits_and_minimum_tick(monkeypatch):
    from src.nautilus_daily import okx_books

    def history(*rows):
        monkeypatch.setattr(okx_books, "TemporaryFile", lambda: archive(*rows))
        monkeypatch.setattr(okx_books, "_download", lambda *args: None)
        return okx_books.history(DAY)

    assert history(row(9, bids=[["0.1", "1"]]))[str(START)][1] == "0.1"
    for change in [row(0, "update"), row(2000, "update"), row(10), row(8, "update", instId="BTC-USDC-SWAP")]:
        with pytest.raises(Invalid):
            history(row(0), change)
    with pytest.raises(Invalid):
        history(row(1, "update", reason="snapshot"))


def test_download_error_and_empty_book_never_persist(tmp_path, monkeypatch):
    from src.nautilus_daily import okx_books

    def unavailable(day, **kw):
        raise HTTPError("archive", 503, "busy", {}, None)

    monkeypatch.setattr(okx_books, "history", unavailable)
    with pytest.raises(HTTPError):
        okx_daily._prepare(tmp_path, DAY, DAY)
    monkeypatch.setattr(okx_books, "history", lambda day, **kw: {})
    with pytest.raises(Invalid, match="快照"):
        okx_daily._prepare(tmp_path, DAY, DAY)
    assert not list(tmp_path.rglob("*.json"))


def test_next_midnight_reads_only_the_first_snapshot(monkeypatch):
    from src.nautilus_daily import okx_books

    stream = archive(row(0), row(1001, "update"), row(okx.HOUR + 1, bids=[]))
    monkeypatch.setattr(okx_books, "urlopen", lambda *args, **kw: stream)
    assert okx_books.history(DAY, opening=True) == {str(START): [START + 1001, "99", "100", "OKX"]}


def test_interrupted_range_is_retried_without_mixing_archive_versions(monkeypatch):
    from http.client import IncompleteRead
    from ssl import SSLError
    from src.nautilus_daily import okx_books

    body = archive(row(1)).getvalue()
    seen = []
    tag = '"first"'

    def request(req, timeout):
        assert req.full_url.endswith(NAME + ".tar.gz")
        if req.get_method() == "HEAD":
            response = io.BytesIO()
            response.headers = {"Content-Length": str(len(body)), "ETag": '"first"'}
            return response
        assert req.headers["If-match"] == '"first"'
        offset, end = map(int, req.headers["Range"].removeprefix("bytes=").split("-"))
        seen.append(offset)
        if offset == 0 and seen.count(0) == 1:
            raise IncompleteRead(b"")
        if offset == 64 and seen.count(64) == 1:
            raise SSLError("record layer failure")
        response = io.BytesIO(body[offset:end + 1])
        response.headers = {"Content-Range": f"bytes {offset}-{end}/{len(body)}", "ETag": tag}
        return response

    monkeypatch.setattr(okx_books, "urlopen", request)
    monkeypatch.setattr(okx_books, "CHUNK", 64, raising=False)
    assert okx_books.history(DAY)[str(START)][0] == START + 1
    assert sorted(seen) == sorted([0, 64, *range(0, len(body), 64)])
    tag = '"changed"'
    with pytest.raises(Invalid, match="分段"):
        okx_books.history(DAY)


def test_partial_cache_rechecks_missing_hours_without_replacing_observations(tmp_path, monkeypatch):
    from src.nautilus_daily import okx_books

    cached = {str(START + okx.HOUR): [START + okx.HOUR + 10, "99", "100", "OKX"]}
    late = {str(START + 2 * okx.HOUR): [START + 2 * okx.HOUR + 9, "101", "102", "OKX"]}
    path = tmp_path / "quotes" / f"{DAY}.json"
    path.parent.mkdir()
    path.write_text(json.dumps(cached))
    monkeypatch.setattr(okx_books, "history", lambda *args, **kw: late)
    assert okx_daily._archive(tmp_path, DAY, False) == cached | late
    assert json.loads(path.read_bytes()) == cached | late
    monkeypatch.setattr(okx_books, "history", lambda *args, **kw: {str(START): [START + 3, "89", "90", "OKX"]})
    assert okx_daily._archive(tmp_path, DAY, True)[str(START)][0] == START + 3


def test_complete_cache_and_known_quotes_need_no_download(tmp_path, monkeypatch):
    cache = {str(t): [t + 9, "99", "100", "OKX"] for t in range(START, START + okx.DAY, okx.HOUR)}
    (tmp_path / "quotes").mkdir()
    (tmp_path / "quotes" / f"{DAY}.json").write_text(json.dumps(cache))
    monkeypatch.setattr(okx_daily.okx_books, "history", lambda *args, **kw: pytest.fail("cache miss"))
    assert okx_daily._archive(tmp_path, DAY, False) == cache
    midnight = START + okx.DAY
    known = {str(midnight): [midnight + 9, "98", "99", "OKX"]}
    assert okx_daily._quotes(tmp_path, DAY, known) == {k: v for k, v in (cache | known).items() if k != str(START)}
    assert len(known) == 1
    midnight_only = {str(START): cache[str(START)]}
    (tmp_path / "quotes" / f"{DAY}.json").write_text(json.dumps(midnight_only))
    assert okx_daily._archive(tmp_path, DAY, True) == midnight_only


def test_staged_repair_reuses_prefix_and_rejects_invalid_pointer(tmp_path):
    from argparse import Namespace
    from datetime import timedelta

    from src.nautilus_daily import exporter, okx_repair

    root, registry = tmp_path / "pub", tmp_path / "private"
    args = Namespace(root=root, series="test", validation=tmp_path / "proof", first=DAY)
    state = registry / ".test-okx"
    second = DAY + timedelta(days=1)
    args.through = DAY
    assert okx_repair.refresh(args, registry, state) == registry
    prefix = registry / args.series / str(DAY)
    prefix.mkdir(parents=True)
    (prefix / "original.json").write_bytes(b"{}")
    for part in ("market", "quotes", "confirmations"):
        (state / part).mkdir(parents=True)
        (state / part / f"{second}.json").write_text('{"quotes": {}}')
    assert okx_repair.refresh(args, registry, state) == registry
    changes = {str(second): {"hour": ["quote"]}}
    target = registry / args.series / ("a" * 64)
    for _ in range(2):
        okx_repair._stage(args, registry, state, target, changes)
    assert (target / args.series / str(DAY) / "original.json").read_bytes() == b"{}"
    assert (target / state.name / "quotes" / f"{second}.json").exists()
    assert (target / state.name / "confirmations" / f"{second}.json").exists()
    assert json.loads((target / state.name / "market" / f"{second}.json").read_bytes())["quotes"] == changes[str(second)]
    pointer = target.parent / "current.json"
    pointer.write_text(json.dumps({"chain": target.name}))
    assert okx_repair.resume(root, registry, args.series) == target
    pointer.write_text('{"chain":"missing"}')
    with pytest.raises(Invalid, match="更正登记目录无效"):
        exporter.active_registry(root, registry, args.series)
