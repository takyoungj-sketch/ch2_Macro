"""ZONE-001 정정 스크립트 시험. DB 없이 돈다.

마지막 왕복 시험만 임시 PostgreSQL이 필요하다. CH2_ZONE001_TEST_PORT에 그 포트를 주면 돌고,
없으면 건너뛴다. 운영 원장이 있는 5432는 거절한다.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys
import uuid

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import zone001_natural_conservation_fix as fix  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


def cand(raw_id=1, raw_zone="자연환경보전", id=10, zone_type="기타", **kw):
    values = dict(
        raw_id=raw_id, raw_zone=raw_zone, source_year=2024, source_month=3, id=id,
        transaction_hash=f"{id or 0:064d}", sigungu_code="43770", zone_type=zone_type,
        contract_year=2024, contract_month=3,
    )
    return fix.Candidate(**{**values, **kw})


def write_manifest(folder: Path, **change) -> Path:
    lines = ["|".join(fix.MANIFEST_HEADER)]
    for db in fix.MANIFEST_DBS:
        dump = folder / f"{db}.dump"
        dump.write_bytes(b"dump")
        lines.append(f"{db}|4|{'a' * 64}|5|{dump}")
    text = "\n".join(lines) + "\n"
    for old, new in change.get("replace", []):
        text = text.replace(old, new, 1)
    path = folder / "MANIFEST.txt"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def no_db(monkeypatch):
    """접속하려 하면 실패한다."""
    def refuse(*_args, **_kw):
        raise AssertionError("DB에 접속하면 안 됨")

    monkeypatch.setattr(fix.psycopg2, "connect", refuse)


# ---------------------------------------------------------------- 대상 조건
@pytest.mark.parametrize("label", ["자연환경보전", " 자연환경보전 ", "자연환경보전\u3000"])
def test_selects_exact_label_after_trim(label):
    assert [t.raw_id for t in fix.select_targets([cand(raw_zone=label)]).targets] == [1]


@pytest.mark.parametrize("label", ["자연환경보전지역", "기타", "관리지역(미세분)", "용도미지정", "", None])
def test_other_labels_are_not_selected(label):
    selection = fix.select_targets([cand(raw_zone=label)])
    assert selection.targets == [] and selection.raw_total == 0


def test_inner_space_variant_is_reported_not_selected():
    selection = fix.select_targets([cand(raw_zone="자연 환경보전")])
    assert selection.targets == [] and selection.spelling_variants == {"자연 환경보전": 1}


@pytest.mark.parametrize("zone", ["자보", "계관", None])
def test_only_old_zone_rows_are_selected(zone):
    selection = fix.select_targets([cand(zone_type=zone)])
    assert selection.targets == [] and sum(selection.one_to_one_by_zone.values()) == 1


def test_unmatched_and_multiple_raw_are_excluded():
    rows = [cand(raw_id=1, id=None, zone_type=None), cand(raw_id=2, id=20), cand(raw_id=2, id=21), cand(raw_id=3, id=30)]
    selection = fix.select_targets(rows)
    assert [t.id for t in selection.targets] == [30]
    assert (selection.raw_total, selection.unmatched, selection.multiple) == (3, 1, 1)


@pytest.mark.parametrize("bad", [
    [cand(raw_zone="관리지역(미세분)")], [cand(zone_type="계관")], [cand(id=None)],
    [cand(id=1), cand(id=2)], [cand(raw_id=1), cand(raw_id=2)],
])
def test_check_targets_stops_on_mixed_rows(bad):
    with pytest.raises(fix.StopCondition):
        fix.check_targets(bad)


def test_count_problem():
    assert fix.count_problem(0) and fix.count_problem(fix.MAX_TARGETS + 1)
    assert fix.count_problem(1) is None and fix.count_problem(fix.MAX_TARGETS) is None


# ---------------------------------------------------------------- 접속 가드
def test_db_url_allows_only_local_land_stats():
    assert fix.parse_db_url(fix.DEFAULT_DB_URL) == ("localhost", 5432)
    assert fix.parse_db_url("postgresql://127.0.0.1/land_stats") == ("127.0.0.1", 5432)


@pytest.mark.parametrize("url", [
    "postgresql://13.209.0.1:5432/land_stats", "postgresql://localhost.example.com/land_stats",
    "postgresql:///land_stats", "postgresql://localhost:5433/land_stats",
    "postgresql://localhost:5432/built_stats", "postgresql://localhost/land_stats?host=10.0.0.1",
    "postgresql://someone@localhost/land_stats",
])
def test_db_url_refuses_other_targets(url):
    with pytest.raises(RuntimeError):
        fix.parse_db_url(url)


@pytest.mark.parametrize("url", [
    "postgresql://postgres:hunter2@localhost:5432/land_stats",
    "postgresql://localhost:5432/land_stats?password=hunter2",
])
def test_db_url_with_password_is_refused_without_echo(url):
    with pytest.raises(RuntimeError, match="password") as caught:
        fix.parse_db_url(url)
    assert "hunter2" not in str(caught.value)


@pytest.mark.parametrize("name", ["PGPASSWORD", "PGHOSTADDR", "PGSERVICE"])
def test_environment_overrides_are_refused(monkeypatch, no_db, name):
    monkeypatch.setenv(name, "x")
    with pytest.raises(RuntimeError, match=name):
        fix.connect(fix.DEFAULT_DB_URL, read_only=True, timeout_ms=0)


# ---------------------------------------------------------------- 인자·MANIFEST
@pytest.mark.parametrize("argv", [
    ["--apply"], ["--expect", "5"], ["--revert", "x.csv"], ["--sha256", "0" * 64],
    ["--apply", "--expect", "5", "--revert", "x.csv", "--sha256", "0" * 64],
])
def test_incomplete_arguments_are_refused(no_db, argv):
    with pytest.raises(SystemExit) as caught:
        fix.main(argv)
    assert caught.value.code == 2


def test_timeout_default_is_unlimited(monkeypatch):
    seen = {}
    monkeypatch.setattr(fix, "dry_run", lambda url, *, timeout_ms: seen.update(url=url, t=timeout_ms) or 0)
    assert fix.main([]) == 0 and seen == {"url": fix.DEFAULT_DB_URL, "t": 0}


def test_valid_manifest(tmp_path):
    fix.validate_manifest(write_manifest(tmp_path))


def test_apply_without_manifest_is_refused(tmp_path, no_db):
    with pytest.raises(RuntimeError, match="MANIFEST"):
        fix.main(["--apply", "--expect", "1", "--manifest", str(tmp_path / "none.txt"), "--out-dir", str(tmp_path)])


@pytest.mark.parametrize("old,new", [
    ("db|bytes", "name|bytes"), ("a" * 64, "a" * 63), ("a" * 64, "z" * 64),
    ("rent_stats|", "other|"), ("|4|", "|5|"), ("|5|", "|0|"), ("land_stats.dump", "gone.dump"),
])
def test_malformed_manifest_is_refused(tmp_path, no_db, old, new):
    path = write_manifest(tmp_path, replace=[(old, new)])
    with pytest.raises(RuntimeError, match="MANIFEST"):
        fix.main(["--apply", "--expect", "1", "--manifest", str(path), "--out-dir", str(tmp_path)])


# ---------------------------------------------------------------- 수 불일치 → ROLLBACK
class FakeConn:
    closed = 0

    def __init__(self):
        self.calls = []

    def commit(self):
        self.calls.append("commit")

    def rollback(self):
        self.calls.append("rollback")

    def close(self):
        self.calls.append("close")


@pytest.mark.parametrize("found,expected", [(2, 3), (2, 1), (0, 0)])
def test_apply_rolls_back_when_count_is_wrong(tmp_path, monkeypatch, capsys, found, expected):
    conn = FakeConn()
    targets = [cand(raw_id=i, id=i) for i in range(1, found + 1)]
    monkeypatch.setattr(fix, "connect", lambda *_a, **_k: conn)
    monkeypatch.setattr(fix, "begin", lambda *_a, **_k: None)
    monkeypatch.setattr(fix, "lock_tables", lambda *_a: None)
    monkeypatch.setattr(fix, "fetch_selection", lambda _c: fix.Selection(targets, found, 0, 0, {}, {}))
    monkeypatch.setattr(fix, "change_zone", lambda *_a, **_k: pytest.fail("UPDATE까지 가면 안 됨"))
    with pytest.raises(RuntimeError):
        fix.apply_fix(
            fix.DEFAULT_DB_URL, expected=expected, manifest=write_manifest(tmp_path),
            out_dir=tmp_path / "out", timeout_ms=0,
        )
    assert conn.calls == ["rollback", "close"]
    assert "ROLLBACK" in capsys.readouterr().out
    assert not (tmp_path / "out").exists()


# ---------------------------------------------------------------- 보관 CSV
def test_archive_round_trip_and_no_overwrite(tmp_path):
    path = tmp_path / "a.csv"
    digest = fix.write_archive(path, [cand(raw_id=1, id=10), cand(raw_id=2, id=20)])
    assert [r[:2] for r in fix.read_archive(path, digest)] == [(10, 1), (20, 2)]
    with pytest.raises(FileExistsError):
        fix.write_archive(path, [cand()])


def test_revert_refuses_wrong_sha(tmp_path, no_db):
    path = tmp_path / "a.csv"
    fix.write_archive(path, [cand()])
    with pytest.raises(RuntimeError, match="sha256"):
        fix.main(["--revert", str(path), "--sha256", "0" * 64])


def test_revert_refuses_other_previous_value(tmp_path, no_db):
    path = tmp_path / "a.csv"
    path.write_text(",".join(fix.CSV_COLUMNS) + f"\n1,1,{'0' * 64},43770,계관\n", encoding="utf-8", newline="")
    with pytest.raises(RuntimeError, match="previous value"):
        fix.main(["--revert", str(path), "--sha256", hashlib.sha256(path.read_bytes()).hexdigest()])


# ---------------------------------------------------------------- 임시 PostgreSQL 왕복
TEST_PORT = os.environ.get("CH2_ZONE001_TEST_PORT")


def make_db(port: int, name: str) -> None:
    """저장소의 실제 스키마 파일로 작은 land_stats를 만든다. 지우지 않는다(임시 클러스터와 함께 버림)."""
    admin = fix.psycopg2.connect(host="127.0.0.1", port=port, dbname="postgres", user="postgres")
    admin.autocommit = True
    fix.execute(admin, f'CREATE DATABASE "{name}"')
    if not fix.rows_of(admin, "SELECT 1 FROM pg_roles WHERE rolname = 'ch2_ro'"):
        fix.execute(admin, "CREATE ROLE ch2_ro LOGIN")
    admin.close()
    conn = fix.psycopg2.connect(host="127.0.0.1", port=port, dbname=name, user="postgres")
    conn.set_client_encoding("UTF8")
    for number in ("001", "034", "035", "037", "038", "073"):
        (path,) = (REPO / "db").glob(f"{number}_*.sql")
        fix.execute(conn, path.read_text(encoding="utf-8-sig"))
    raws = ["자연환경보전", " 자연환경보전 ", "자연환경보전", "자연환경보전지역", "기타", "관리지역(미세분)", None,
            "자연환경보전", "자연환경보전", "자연 환경보전"]
    for i, zone in enumerate(raws, 1):
        fix.execute(conn, "INSERT INTO land_transactions_raw (id, source_year, source_month, raw_data) "
                          "VALUES (%s, 2024, 3, jsonb_build_object('zone_type', %s::text))", (i, zone))
    # 1·2·3은 대상. 4~7·10은 다른 원천 값, 8은 무대응, 9는 원장 둘. 100은 전부터 '자보'인 행.
    ledger = [(i, i, "기타") for i in (1, 2, 3, 4, 5, 6, 7, 10)] + [(90, 9, "기타"), (91, 9, "기타"), (100, None, "자보")]
    for id_, raw_id, zone in ledger:
        fix.execute(
            conn,
            "INSERT INTO land_transactions (id, transaction_hash, contract_year, contract_month, beopjungri_code, "
            "sido_code, sigungu_code, zone_type, total_price_10k, raw_id) "
            "VALUES (%s, %s, 2024, 3, '4377025601', '43', '43770', %s, %s, %s)",
            (id_, f"{id_:064d}", zone, id_ * 100, raw_id),
        )
    fix.execute(conn, "INSERT INTO land_transaction_trait_link (transaction_hash, link_status, price_status, "
                      "code_resolution, rule_version) VALUES (%s, 'other_unmatched', 'none', 'held', 't')", (f"{1:064d}",))
    fix.execute(conn, "INSERT INTO land_correction_rules (total_price_10k, conflict_type, action, action_value) "
                      "VALUES (200, 'zone_type', 'set_zone_type', '계관')")
    fix.execute(conn, "GRANT SELECT ON ALL TABLES IN SCHEMA public TO ch2_ro")
    conn.commit()
    conn.close()


@pytest.mark.skipif(not TEST_PORT, reason="CH2_ZONE001_TEST_PORT 없음")
def test_apply_recheck_revert_round_trip(tmp_path, monkeypatch, capsys):
    port = int(TEST_PORT)
    assert port != 5432
    name = f"zone001_t_{uuid.uuid4().hex[:8]}"
    make_db(port, name)
    monkeypatch.setattr(fix, "DB_NAME", name)
    monkeypatch.setattr(fix, "ALLOWED_PORT", port)
    url = ["--db-url", f"postgresql://127.0.0.1:{port}/{name}"]
    apply = [*url, "--manifest", str(write_manifest(tmp_path)), "--apply", "--expect"]

    def query(sql, *, write=False):
        conn = fix.psycopg2.connect(host="127.0.0.1", port=port, dbname=name, user="postgres")
        conn.set_client_encoding("UTF8")
        if write:
            fix.execute(conn, sql)
            conn.commit()
            out = None
        else:
            out = fix.rows_of(conn, sql)
        conn.close()
        return out

    def ledger():
        return query("SELECT to_jsonb(t) FROM land_transactions t ORDER BY id")

    start = ledger()

    assert fix.main(url) == 0
    out = capsys.readouterr().out
    for line in ("targets: 3", "raw_unmatched: 1", "raw_multiple: 1", "ledger_new_zone: 1", "active_rule_overlap: 1",
                 'spelling_variants_not_selected: {"자연 환경보전": 1}'):
        assert f"  {line}\n" in out
    assert ledger() == start

    # 수가 다르면 ROLLBACK
    with pytest.raises(RuntimeError, match="--expect"):
        fix.main([*apply, "4", "--out-dir", str(tmp_path / "wrong")])
    assert ledger() == start

    # UPDATE 때 다른 열까지 바뀌면 검증에 걸려 ROLLBACK
    query("CREATE FUNCTION touch() RETURNS trigger LANGUAGE plpgsql AS "
          "$$BEGIN NEW.updated_at = now() + interval '1 day'; RETURN NEW; END$$; "
          "CREATE TRIGGER touch BEFORE UPDATE ON land_transactions FOR EACH ROW EXECUTE FUNCTION touch()", write=True)
    with pytest.raises(RuntimeError, match="zone_type 말고"):
        fix.main([*apply, "3", "--out-dir", str(tmp_path / "trigger")])
    assert ledger() == start
    query("ALTER TABLE land_transactions DISABLE TRIGGER touch", write=True)

    capsys.readouterr()
    assert fix.main([*apply, "3", "--out-dir", str(tmp_path / "ok")]) == 0
    out = capsys.readouterr().out
    assert "COMMIT" in out and "RECHECK remaining=0" in out
    assert ledger() == [({**r, "zone_type": "자보"} if r["id"] in (1, 2, 3) else r,) for (r,) in start]

    # 2회차는 대상 0으로 거절
    assert fix.main(url) == 2
    with pytest.raises(RuntimeError):
        fix.main([*apply, "3", "--out-dir", str(tmp_path / "again")])

    # 되돌리기: 하나라도 '자보'가 아니면 전부 ROLLBACK, 맞으면 처음 상태(전부터 '자보'인 행은 그대로)
    (archive,) = (tmp_path / "ok").glob("*.csv")
    revert = [*url, "--revert", str(archive), "--sha256", fix.file_sha256(archive)]
    query("UPDATE land_transactions SET zone_type = '계관' WHERE id = 2", write=True)
    changed = ledger()
    with pytest.raises(RuntimeError, match="바뀐 행"):
        fix.main(revert)
    assert ledger() == changed
    query("UPDATE land_transactions SET zone_type = '자보' WHERE id = 2", write=True)
    assert fix.main(revert) == 0
    assert ledger() == start
