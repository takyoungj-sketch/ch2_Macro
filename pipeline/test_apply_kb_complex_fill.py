# -*- coding: utf-8 -*-
"""KB 단지 속성 채움 스크립트 시험. DB 없이 돈다.

마지막 왕복 시험만 임시 PostgreSQL이 필요하다. CH2_KB_FILL_TEST_PORT에 그 포트를 주면 돌고,
없으면 건너뛴다. 실제 DB가 있는 5432는 거절한다.
"""
from __future__ import annotations

import csv
import os
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import apply_kb_complex_fill as kb  # noqa: E402

COLUMNS = ["상태", "building_key", "세대수", "KB_시공사", "KB_주차대수", "KB_세대당주차", "KB_세대수"]


def key(n):
    return f"{n:064x}"


def line(n, *, status="완료", builder="가나건설", park="120", per="1.2", hh="100"):
    return dict(zip(COLUMNS, [status, key(n), hh, builder, park, per, hh]))


def rec(n, **kw):
    return {"building_key": key(n), "parking_total": None, "parking_per_household": None, "builder_raw": None,
            "attr_quality_flags": None, "households": 100, "other": "x", **kw}


@pytest.fixture
def files(tmp_path, monkeypatch):
    """네 명단을 임시 폴더로 바꾼다. files(1=[...], ...)로 내용을 준다."""
    paths = [tmp_path / p.name for p in kb.FILES]
    monkeypatch.setattr(kb, "FILES", paths)

    def write(*stages):
        for path, rows in zip(paths, [*stages, [], [], [], []]):
            with path.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, COLUMNS)
                writer.writeheader()
                writer.writerows(rows)

    return write


@pytest.fixture
def no_db(monkeypatch):
    monkeypatch.setattr(kb.psycopg2, "connect", lambda *_a, **_k: pytest.fail("DB에 접속하면 안 됨"))


class FakeConn:
    """SELECT 결과만 흉내 낸다. 실행한 SQL과 commit·rollback을 기록한다."""

    closed = 0

    def __init__(self, recs, lost_updates=0):
        self.recs, self.lost, self.log = recs, lost_updates, []

    def cursor(self):
        conn = self

        class Cursor:
            rowcount = 0

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def execute(self, query, params=None):
                conn.log.append(query.split()[0])
                if query.startswith("UPDATE"):
                    self.rowcount = 0 if conn.lost else 1
                    conn.lost = max(conn.lost - 1, 0)
                self.rows = (
                    [tuple(r[c] for c in ("building_key", *kb.STATE_COLUMNS, "households", "other")) for r in conn.recs]
                    if "to_jsonb" in query else [(0, 0)]
                )

            def fetchall(self):
                return self.rows

        return Cursor()

    def commit(self):
        self.log.append("commit")

    def rollback(self):
        self.log.append("rollback")

    def close(self):
        self.log.append("close")


# ---------------------------------------------------------------- 명단
def test_stage4_is_read():
    """저장소의 실제 명단. 4단계 6,674 + 3단계 갱신판 2,935가 들어오고 겹치지 않는다."""
    done = kb.load_done()
    per_file = [sum(i["file"] == p.name for i in done.values()) for p in kb.FILES]
    assert per_file == [619, 758, 2935, 6674]


def test_only_done_rows_are_loaded(files):
    files([line(1), line(2, status="보류")], [line(3, status="대기")], [], [line(4, builder="가" * 201)])
    done = kb.load_done()
    assert set(done) == {key(1), key(4)} and done[key(4)]["builder"] == ""


@pytest.mark.parametrize("stages", [([line(1)], [], [], [line(1)]), ([line(1), line(1)],)])
def test_overlapping_keys_stop(files, stages):
    files(*stages)
    with pytest.raises(RuntimeError, match="겹침 1건"):
        kb.load_done()


# ---------------------------------------------------------------- 판정
def plan(n_line, record):
    item = {"file": "f", "park": 120, "per": Decimal("1.2"), "hh": Decimal(100), "kbhh": Decimal(100),
            "builder": "가나건설", **n_line}
    return kb.build_plan({key(1): item}, {key(1): record} if record else {})


def test_fills_only_blanks():
    by_key, _ = plan({}, rec(1, attr_quality_flags="hh_zero"))
    row = by_key[key(1)]
    assert kb.kind_of(row) == "both"
    assert kb.after_state((None, None, None, "hh_zero"), row) == (
        120, Decimal("1.200"), "가나건설", "hh_zero,kb_internet_parking,kb_internet_builder")

    by_key, skip = plan({}, rec(1, builder_raw="원래건설"))
    assert kb.kind_of(by_key[key(1)]) == "parking_only" and skip["builder_kept"] == 1
    assert kb.after_state((None, None, "원래건설", None), by_key[key(1)])[2] == "원래건설"

    by_key, skip = plan({}, rec(1, parking_per_household=Decimal("1.0"), builder_raw=" "))
    assert kb.kind_of(by_key[key(1)]) == "builder_only" and skip["park_kept"] == 1

    by_key, skip = plan({}, rec(1, parking_total=5, builder_raw="원래건설"))
    assert by_key == {}
    assert plan({}, None) == ({}, {"no_row": 1, "builder_kept": 0, "builder_blank": 0, "park_kept": 0, "no_ratio": 0})


def test_ratio_fallback_and_implausible_flag():
    by_key, _ = plan({"per": None, "park": 600}, rec(1))
    assert by_key[key(1)]["pp"] == Decimal("6.000") and "parking_implausible" in by_key[key(1)]["flags"]
    by_key, skip = plan({"per": None, "hh": None, "kbhh": None, "builder": ""}, rec(1, households=None))
    assert by_key == {} and skip["no_ratio"] == 1 and skip["builder_blank"] == 1


# ---------------------------------------------------------------- dry-run·가드
def test_dry_run_never_updates(files, monkeypatch, capsys):
    files([line(1)], [], [], [line(2), line(3)])
    conn = FakeConn([rec(1, parking_total=1, builder_raw="원래건설"), rec(2)])
    seen = {}
    monkeypatch.setattr(kb, "connect", lambda _u, **kw: seen.update(kw) or conn)
    assert kb.main(["--dry-run"]) == 0
    assert seen["read_only"] is True
    assert set(conn.log) == {"SELECT", "rollback", "close"}
    out = capsys.readouterr().out
    assert "done_keys 3" in out and "changed_rows 1 parking_only 0 builder_only 0 both 1" in out and "no_row 1" in out


def test_dry_run_stops_above_preview(files, monkeypatch, capsys):
    files([line(1), line(2)])
    monkeypatch.setattr(kb, "PREVIEW_ROWS", 1)
    monkeypatch.setattr(kb, "connect", lambda _u, **_k: FakeConn([rec(1), rec(2)]))
    assert kb.main(["--dry-run"]) == 2 and "STOP" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    [], ["--apply"], ["--apply", "--out-dir", "x"], ["--apply", "--expect-rows", "5"],
    ["--apply", "--expect-rows", "0", "--out-dir", "x"], ["--apply", "--expect-rows", "7083", "--out-dir", "x"],
    ["--dry-run", "--expect-rows", "5"], ["--dry-run", "--apply"], ["--revert", "x.csv"],
])
def test_incomplete_arguments_are_refused(no_db, argv):
    with pytest.raises(SystemExit) as caught:
        kb.main(argv)
    assert caught.value.code == 2


@pytest.mark.parametrize("url", [
    "postgresql://postgres:hunter2@localhost:5432/collective_stats",
    "postgresql://localhost/collective_stats?password=hunter2",
    "postgresql://10.0.0.1/collective_stats", "postgresql://localhost:5433/collective_stats",
    "postgresql://localhost/land_stats", "postgresql://localhost/collective_stats?host=10.0.0.1",
])
def test_refused_urls_do_not_leak(no_db, files, url):
    files()
    with pytest.raises(RuntimeError) as caught:
        kb.main(["--dry-run", "--db-url", url])
    assert "hunter2" not in str(caught.value)


def test_pgpassword_is_refused(monkeypatch, no_db):
    monkeypatch.setenv("PGPASSWORD", "x")
    with pytest.raises(RuntimeError, match="PGPASSWORD"):
        kb.connect(kb.DEFAULT_DB_URL, read_only=True, timeout_ms=0)


def test_apply_rolls_back_when_planned_rows_differ(files, monkeypatch, tmp_path):
    files([line(1), line(2)])
    conn = FakeConn([rec(1), rec(2)])
    monkeypatch.setattr(kb, "connect", lambda _u, **_k: conn)
    with pytest.raises(RuntimeError, match="--expect-rows"):
        kb.main(["--apply", "--expect-rows", "1", "--out-dir", str(tmp_path / "out")])
    assert "UPDATE" not in conn.log and conn.log[-2:] == ["rollback", "close"]
    assert not (tmp_path / "out").exists()


def test_apply_rolls_back_when_updated_rows_differ(files, monkeypatch, tmp_path):
    files([line(1), line(2)])
    conn = FakeConn([rec(1), rec(2)], lost_updates=1)
    monkeypatch.setattr(kb, "connect", lambda _u, **_k: conn)
    with pytest.raises(RuntimeError, match="바뀐 행"):
        kb.main(["--apply", "--expect-rows", "2", "--out-dir", str(tmp_path / "out")])
    assert conn.log.count("UPDATE") == 2 and "commit" not in conn.log and conn.log[-2:] == ["rollback", "close"]


# ---------------------------------------------------------------- 보관 CSV
ROW = (key(1), (None, None, "", None), (120, Decimal("1.200"), '가나, "주"', "kb_internet_parking"))


def test_archive_keeps_null_and_blank_apart(tmp_path):
    path = tmp_path / "a.csv"
    digest = kb.write_archive(path, [ROW])
    assert kb.read_archive(path, digest) == [ROW]
    with pytest.raises(FileExistsError):
        kb.write_archive(path, [ROW])


def test_revert_refuses_wrong_sha(tmp_path, no_db):
    path = tmp_path / "a.csv"
    kb.write_archive(path, [ROW])
    with pytest.raises(RuntimeError, match="sha256"):
        kb.main(["--revert", str(path), "--sha256", "0" * 64])


# ---------------------------------------------------------------- 임시 PostgreSQL 왕복
TEST_PORT = os.environ.get("CH2_KB_FILL_TEST_PORT")


@pytest.mark.skipif(not TEST_PORT, reason="CH2_KB_FILL_TEST_PORT 없음")
def test_apply_and_revert_round_trip(files, monkeypatch, tmp_path, capsys):
    port = int(TEST_PORT)
    assert port != 5432
    name = f"kb_fill_t_{uuid.uuid4().hex[:8]}"

    def connect(db):
        conn = kb.psycopg2.connect(host="127.0.0.1", port=port, dbname=db, user="postgres")
        conn.set_client_encoding("UTF8")
        conn.autocommit = True
        return conn

    admin = connect("postgres")
    kb.execute(admin, f'CREATE DATABASE "{name}"')
    if not kb.fetch(admin, "SELECT 1 FROM pg_roles WHERE rolname = 'ch2_ro'"):
        kb.execute(admin, "CREATE ROLE ch2_ro LOGIN")
    admin.close()
    db = connect(name)
    for number in ("049", "052", "066"):
        (path,) = (kb.ROOT / "db").glob(f"{number}_*.sql")
        kb.execute(db, path.read_text(encoding="utf-8-sig"))
    kb.execute(db, f"GRANT SELECT ON {kb.TABLE} TO ch2_ro")
    # 1 둘 다 빔, 2 주차만 빔, 3 시공사만 빔, 4 다 참, 5 행 없음, 6 다른 판, 7 명단에 없음
    for n, ym, pt, pp, builder, flags in [
        (1, "202607", None, None, "", None), (2, "202607", None, None, "원래건설", "hh_zero"),
        (3, "202607", 9, None, None, None), (4, "202607", 9, 1, "원래건설", None),
        (6, "202601", None, None, None, None), (7, "202607", None, None, None, None),
    ]:
        kb.execute(
            db,
            f"INSERT INTO {kb.TABLE} (snapshot_ym, asset_type, building_key, match_tier, match_rule, households, "
            "parking_total, parking_per_household, builder_raw, attr_quality_flags) "
            "VALUES (%s, 'apartment', %s, 'A', 't', 100, %s, %s, %s, %s)", (ym, key(n), pt, pp, builder, flags),
        )

    def table():
        return kb.fetch(db, f"SELECT to_jsonb(t) FROM {kb.TABLE} t ORDER BY id")

    files([line(1, park="600", per="")], [line(2)], [line(3), line(4)], [line(5), line(6)])
    monkeypatch.setattr(kb, "DB_NAME", name)
    monkeypatch.setattr(kb, "ALLOWED_PORT", port)
    url = ["--db-url", f"postgresql://127.0.0.1:{port}/{name}"]
    start = table()

    assert kb.main([*url, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "changed_rows 3 parking_only 1 builder_only 1 both 1" in out and "parking_implausible 1" in out
    assert table() == start

    with pytest.raises(RuntimeError, match="--expect-rows"):
        kb.main([*url, "--apply", "--expect-rows", "2", "--out-dir", str(tmp_path / "wrong")])
    assert table() == start

    assert kb.main([*url, "--apply", "--expect-rows", "3", "--out-dir", str(tmp_path / "ok")]) == 0
    applied = table()
    values = {r["building_key"]: tuple(r[c] for c in kb.STATE_COLUMNS) for (r,) in applied if r["snapshot_ym"] == "202607"}
    assert values == {
        key(1): (600, 6.0, "가나건설", "kb_internet_parking,parking_implausible,kb_internet_builder"),
        key(2): (120, 1.2, "원래건설", "hh_zero,kb_internet_parking"),
        key(3): (9, None, "가나건설", "kb_internet_builder"),
        key(4): (9, 1.0, "원래건설", None),
        key(7): (None, None, None, None),
    }
    capsys.readouterr()
    assert kb.main([*url, "--dry-run"]) == 0 and "changed_rows 0 " in capsys.readouterr().out

    # 그 뒤 누가 한 행이라도 바꿨으면 전부 그대로 두고, 같으면 처음 상태로 돌아간다.
    (archive,) = (tmp_path / "ok").glob("*.csv")
    revert = [*url, "--revert", str(archive), "--sha256", kb.hashlib.sha256(archive.read_bytes()).hexdigest()]
    kb.execute(db, f"UPDATE {kb.TABLE} SET builder_raw = '다른건설' WHERE building_key = %s", (key(1),))
    changed = table()
    with pytest.raises(RuntimeError, match="또 바뀐 행 1건"):
        kb.main(revert)
    assert table() == changed
    kb.execute(db, f"UPDATE {kb.TABLE} SET builder_raw = '가나건설' WHERE building_key = %s", (key(1),))
    assert kb.main(revert) == 0
    assert table() == start
    db.close()
