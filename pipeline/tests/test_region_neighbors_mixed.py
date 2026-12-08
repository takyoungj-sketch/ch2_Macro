"""IMP-014 2a: 리+법정동 파일 출력 모드, 완전성 검사, 비교 분류. VWorld·DB는 가짜."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from shapely.geometry import box, mapping

_PIPELINE = Path(__file__).resolve().parents[1]
if str(_PIPELINE) not in sys.path:
    sys.path.insert(0, str(_PIPELINE))

import build_region_neighbors as builder  # noqa: E402
import check_region_neighbors_ready as ready  # noqa: E402
import compare_region_neighbors as compare  # noqa: E402
from app.map import selectability, vworld_client  # noqa: E402

DONG = "4311110100"  # 일반 동
GA = "4311110200"  # 북문로1가
SEJONG = "3611010100"  # 세종 동
EUP = "4311131000"  # 면 (리 자식 있음)
RI_A = "4311131021"
RI_B = "4311131022"
ACTIVE = {DONG, GA, SEJONG, RI_A, RI_B}


class _Result:
    def __init__(self, codes):
        self.rows = [SimpleNamespace(_mapping={"code": c, "parent_prefix": c[:8]}, code=c) for c in codes]

    def fetchall(self):
        return [_Row(r._mapping) for r in self.rows]


class _Row:
    def __init__(self, mapping_):
        self._mapping = mapping_

    def __getitem__(self, index):
        return self._mapping["code"]


class FakeCatalog:
    """region_codes 읽기 흉내."""

    def __init__(self, active=ACTIVE):
        self.active = set(active)

    def execute(self, statement, params=None):
        if not params:
            return _Result(sorted(self.active))
        codes, parents = set(params["codes"]), set(params["parents"])
        return _Result(
            sorted(c for c in self.active if c in codes or (c[:8] in parents and not c.endswith("00")))
        )


def _feature(field, code, name, x, *, y=0.0, width=1.0):
    name_field = {"li_cd": "li_kor_nm", "emd_cd": "emd_kor_nm"}[field]
    geom = mapping(box(127 + x * 0.01, 36 + y * 0.01, 127 + (x + width) * 0.01, 36.01 + y * 0.01))
    return {"type": "Feature", "geometry": geom, "properties": {field: code, name_field: name}}


def _layers():
    """x축으로 붙어 있는 동 · …가 · 리 · 리, 그리고 면 전체 덩어리."""
    return {
        ("LT_C_ADEMD_INFO", "43111"): [
            _feature("emd_cd", DONG[:8], "가덕동", 0),
            _feature("emd_cd", GA[:8], "북문로1가", 1),
            _feature("emd_cd", EUP[:8], "낭성면", 2, width=2),
        ],
        ("LT_C_ADRI_INFO", "43111"): [
            _feature("li_cd", RI_A, "에이리", 2),
            _feature("li_cd", RI_B, "비리", 3),
        ],
        ("LT_C_ADEMD_INFO", "36110"): [_feature("emd_cd", SEJONG[:8], "반곡동", 50)],
        ("LT_C_ADRI_INFO", "36110"): [],
    }


class FakeVWorld:
    def __init__(self, layers=None, *, page_size=1000, fail=0):
        self.layers = layers if layers is not None else _layers()
        self.page_size = page_size
        self.fail = fail
        self.calls = []

    def __call__(self, *, api_key, domain, data, attr_filter, page=1):
        sig5 = attr_filter.split(":")[-1].rstrip("%")
        self.calls.append((data, sig5, page))
        if self.fail:
            self.fail -= 1
            raise ValueError("VWorld network error")
        items = self.layers.get((data, sig5), [])
        part = items[(page - 1) * self.page_size : page * self.page_size]
        pages = -(-len(items) // self.page_size)
        return {"features": part, "raw_count": len(part), "total": len(items), "page_total": pages}


def _build(tmp_path, fake, *, targets=("36110", "43111"), **kwargs):
    kwargs.setdefault("sleep", lambda _s: None)
    return builder.build_to_files(
        FakeCatalog(),
        out_dir=tmp_path,
        targets=list(targets) if targets else None,
        sido=None,
        api_key="k",
        domain="d",
        fetch_page=fake,
        **kwargs,
    )


def _rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def _coverage(path):
    return json.loads((path / "coverage.json").read_text(encoding="utf-8"))


def test_dong_judgement_uses_catalog_not_names():
    kinds = builder.classify_legal_codes(FakeCatalog(), [DONG, GA, SEJONG, EUP, RI_A, "4311110900"])
    assert kinds == {
        DONG: "dong",
        GA: "dong",
        SEJONG: "dong",
        EUP: "eupmyeon",
        RI_A: "ri",
        "4311110900": "unknown",
    }


def test_classification_matches_selectability_when_parent_and_ri_are_both_active():
    catalog = FakeCatalog(ACTIVE | {EUP})
    codes = [EUP, RI_A, DONG, "4311131099"]
    collection = {"features": [{"properties": {"ch2_code": c}} for c in codes]}
    selectability.annotate_beopjungri_features(catalog, collection)
    shown = {c: f["properties"]["ch2_kind"] for c, f in zip(codes, collection["features"])}
    kinds = builder.classify_legal_codes(catalog, codes)
    assert {c: kinds[c] for c in (EUP, RI_A, DONG)} == {c: shown[c] for c in (EUP, RI_A, DONG)}
    assert kinds[EUP] == "dong"
    assert kinds["4311131099"] == "unknown"  # 대장에 없는 리는 노드가 아니다


def test_file_output_mixes_ri_and_dong_without_eupmyeon(tmp_path):
    run = _build(tmp_path, FakeVWorld())
    assert run["coverage_status"] == "complete"
    nodes = {r["code"]: r["kind"] for r in _rows(tmp_path / "nodes.csv")}
    assert nodes == {DONG: "dong", GA: "dong", SEJONG: "dong", RI_A: "ri", RI_B: "ri"}
    directed = [(r["code"], r["neighbor_code"]) for r in _rows(tmp_path / "edges.csv")]
    assert len(directed) == len(set(directed))
    assert all(a != b and (b, a) in directed for a, b in directed)
    assert {(a, b) for a, b in directed if a < b} == {(DONG, GA), (GA, RI_A), (RI_A, RI_B)}
    row = _coverage(tmp_path)["sigungu"]["43111"]
    assert (row["collected_ri"], row["collected_dong"], row["excluded_eupmyeon"]) == (2, 2, 1)
    assert row["catalog_only"] == [] and row["vworld_only"] == []


def test_pagination_continues_until_total(tmp_path):
    fake = FakeVWorld(page_size=1)
    run = _build(tmp_path, fake, targets=["43111"])
    assert run["coverage_status"] == "complete"
    assert [p for layer, _s, p in fake.calls if layer == "LT_C_ADEMD_INFO"] == [1, 2, 3]
    assert run["nodes"] == 4


def test_short_page_is_incomplete_and_not_saved(tmp_path):
    def short(**kwargs):
        result = FakeVWorld()(**kwargs)
        result["total"] += 1
        return result

    run = _build(tmp_path, short, targets=["43111"])
    assert run["coverage_status"] == "incomplete"
    assert "page_short:ri" in _coverage(tmp_path)["sigungu"]["43111"]["reasons"]
    assert not (tmp_path / "raw" / "43111.json").exists()


def test_retry_then_success_and_final_failure(tmp_path):
    waits = []
    run = _build(tmp_path / "a", FakeVWorld(fail=2), targets=["43111"], sleep=waits.append)
    assert run["coverage_status"] == "complete"
    assert run["vworld"]["retries"] == 2 and waits == [1, 2]

    fake = FakeVWorld(fail=4)
    run = _build(tmp_path / "b", fake, targets=["43111"])
    assert run["coverage_status"] == "incomplete" and len(fake.calls) == 4
    assert _coverage(tmp_path / "b")["sigungu"]["43111"]["reasons"][0].startswith("fetch_failed")


def test_empty_result_is_not_success(tmp_path):
    layers = _layers()
    layers[("LT_C_ADRI_INFO", "43111")] = []
    run = _build(tmp_path, FakeVWorld(layers), targets=["43111"])
    assert run["coverage_status"] == "incomplete"
    assert "empty:ri" in _coverage(tmp_path)["sigungu"]["43111"]["reasons"]
    assert not (tmp_path / "raw" / "43111.json").exists()


RETIRED = "41590"
RETIRED_DONG = "4159011700"


def _build_retired(tmp_path, fake, *, targets=("36110", RETIRED), **kwargs):
    return builder.build_to_files(
        FakeCatalog(ACTIVE | {RETIRED_DONG}),
        out_dir=tmp_path,
        targets=list(targets),
        sido=None,
        api_key="k",
        domain="d",
        fetch_page=fake,
        sleep=lambda _s: None,
        **kwargs,
    )


def test_known_retired_with_no_features_is_excluded(tmp_path):
    assert RETIRED in builder.KNOWN_RETIRED_SIGUNGU
    run = _build_retired(tmp_path, FakeVWorld())
    assert run["coverage_status"] == "complete_with_exclusions"
    coverage = _coverage(tmp_path)
    expected = {RETIRED: {"reason": builder.KNOWN_RETIRED_SIGUNGU[RETIRED], "catalog_codes": 1}}
    assert coverage["excluded_known"] == expected and run["excluded_known"] == expected
    assert coverage["sigungu"][RETIRED]["status"] == "excluded_known"
    assert coverage["incomplete_sigungu"] == [] and coverage["catalog_only_total"] == 0
    assert not (tmp_path / "raw" / f"{RETIRED}.json").exists()
    assert (tmp_path / "raw" / "36110.json").exists()
    assert "41590(대장 코드 1)" in compare._excluded_line(coverage["excluded_known"])


@pytest.mark.parametrize("layer, field", [("LT_C_ADEMD_INFO", "emd_cd"), ("LT_C_ADRI_INFO", "li_cd")])
def test_known_retired_with_any_feature_is_incomplete(tmp_path, layer, field):
    layers = _layers()
    code = RETIRED_DONG[:8] if field == "emd_cd" else "4159025021"
    layers[(layer, RETIRED)] = [_feature(field, code, "이름", 80)]
    run = _build_retired(tmp_path, FakeVWorld(layers))
    assert run["coverage_status"] == "incomplete" and run["excluded_known"] == {}
    row = _coverage(tmp_path)["sigungu"][RETIRED]
    assert row["status"] == "incomplete" and "known_retired_has_data" in row["reasons"]
    assert not (tmp_path / "raw" / f"{RETIRED}.json").exists()


def test_known_retired_without_total_is_not_excluded(tmp_path):
    def no_total(**kwargs):
        return {**FakeVWorld()(**kwargs), "total": None}

    run = _build_retired(tmp_path, no_total, targets=[RETIRED])
    assert run["coverage_status"] == "incomplete" and run["excluded_known"] == {}


def test_unlisted_empty_stays_incomplete_unless_added(tmp_path):
    layers = _layers()
    layers[("LT_C_ADEMD_INFO", "36110")] = []
    run = _build_retired(tmp_path / "a", FakeVWorld(layers), targets=["36110"])
    assert run["coverage_status"] == "incomplete" and run["excluded_known"] == {}
    assert "empty:dong" in _coverage(tmp_path / "a")["sigungu"]["36110"]["reasons"]

    run = _build_retired(tmp_path / "b", FakeVWorld(layers), targets=["36110"], retired={"36110": "시험"})
    assert run["coverage_status"] == "complete_with_exclusions"
    assert run["excluded_known"] == {"36110": {"reason": "시험", "catalog_codes": 1}}


@pytest.mark.parametrize(
    "status, code", [("complete", 0), ("complete_with_exclusions", 0), ("incomplete", 2)]
)
def test_exit_code_by_coverage_status(monkeypatch, tmp_path, status, code):
    class Conn:
        def execution_options(self, **kwargs):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    seen = {}
    argv = ["x", "--sigungu", RETIRED, "--output", str(tmp_path), "--retired-sigungu", "99999=시험"]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(builder, "_vworld_creds", lambda: ("k", "d"))
    monkeypatch.setattr(builder, "create_engine", lambda url: SimpleNamespace(connect=Conn))
    monkeypatch.setattr(
        builder, "build_to_files", lambda conn, **kw: seen.update(kw) or {"coverage_status": status}
    )
    with pytest.raises(SystemExit) as stop:
        builder.main()
    assert stop.value.code == code and seen["retired"] == {"99999": "시험"}


def test_resume_skips_saved_sigungu(tmp_path):
    first = FakeVWorld()
    _build(tmp_path, first)
    second = FakeVWorld()
    run = _build(tmp_path, second)
    assert second.calls == [] and run["resumed_sigungu"] == 2
    assert run["coverage_status"] == "complete" and run["nodes"] == 5


def test_call_limit_stops_and_marks_incomplete(tmp_path):
    fake = FakeVWorld()
    run = _build(tmp_path, fake, max_calls=2)
    assert len(fake.calls) == 2 and run["coverage_status"] == "incomplete"
    assert _coverage(tmp_path)["sigungu"]["43111"]["reasons"] == ["call_limit"]


def test_national_scope_uses_active_catalog_sigungu(tmp_path):
    run = _build(tmp_path, FakeVWorld(), targets=None)
    assert run["scope"] == "all" and run["target_sigungu"] == ["36110", "43111"]


def test_indexed_edges_match_existing_build_edges():
    features = []
    for i in range(30):
        # 맞닿음·겹침·버퍼 안 틈·버퍼 밖 틈이 섞인 격자
        x = (i % 6) * 1.0 + (0.003 if i % 4 == 1 else 0) + (0.2 if i % 7 == 3 else 0)
        features.append(_feature("li_cd", f"43111310{i + 21:02d}", "리", x, y=(i // 6) * 1.004))
    expected = builder.build_edges(features, level="beopjungri")
    geometries = {
        f["properties"]["li_cd"]: builder._prepare_geometry("c", f["geometry"]) for f in features
    }
    got, errors = builder.compute_edges_indexed(geometries)
    assert errors == [] and got == expected and 0 < len(got) < 30 * 29 / 2


def test_overlaps_record_large_intersections_only():
    a = box(127.0, 36.0, 127.01, 36.01)
    geometries = {"a": a, "b": box(127.009, 36.0, 127.02, 36.01), "c": box(126.99, 36.0, 127.0, 36.01)}
    edges, _ = builder.compute_edges_indexed(geometries)
    found = builder.find_overlaps(geometries, edges)
    assert [(x, y) for x, y, _area in found] == [("a", "b")]
    assert found[0][2] == pytest.approx(99_900, rel=0.05)


def test_output_dir_guard():
    for bad in ("", str(Path.home()), str(builder._ROOT), Path.cwd().anchor):
        with pytest.raises(SystemExit):
            builder._checked_output_dir(bad)


def test_db_mode_flow_unchanged_without_output(monkeypatch):
    log = []

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, *args):
            return SimpleNamespace(scalar=lambda: 0)

    monkeypatch.setattr(sys, "argv", ["x", "--sigungu", "43111", "--sleep", "0"])
    monkeypatch.setattr(builder, "_vworld_creds", lambda: ("k", "d"))
    monkeypatch.setattr(builder, "create_engine", lambda url: SimpleNamespace(connect=Conn))
    monkeypatch.setattr(builder, "ensure_region_neighbors_table", lambda e: log.append("ddl"))
    monkeypatch.setattr(builder, "run_file_mode", lambda a: pytest.fail("file mode"))
    monkeypatch.setattr(
        builder, "build_one_sigungu", lambda e, **kw: log.append((kw["level"], kw["sig5"])) or (0, 0)
    )
    builder.main()
    assert log == ["ddl", ("eupmyeondong", "43111")]


def test_db_mode_ri_still_excludes_dong():
    feat = {"properties": {"ch2_code": DONG}}
    assert builder._code_of(feat, level="beopjungri") is None


def test_output_mode_never_touches_db_writes(monkeypatch, tmp_path):
    seen = {}

    class Conn:
        def execution_options(self, **kwargs):
            seen["options"] = kwargs
            return self

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(
        sys, "argv", ["x", "--sigungu", "43111,36110", "--output", str(tmp_path), "--skip-existing"]
    )
    monkeypatch.setattr(builder, "_vworld_creds", lambda: ("k", "d"))
    monkeypatch.setattr(builder, "create_engine", lambda url: SimpleNamespace(connect=Conn))
    for name in ("ensure_region_neighbors_table", "upsert_edges", "sigungu_already_built"):
        monkeypatch.setattr(builder, name, lambda *a, **k: pytest.fail("DB mode call"))

    def fake_build(conn, **kwargs):
        seen["targets"] = kwargs["targets"]
        return {"coverage_status": "incomplete"}

    monkeypatch.setattr(builder, "build_to_files", fake_build)
    with pytest.raises(SystemExit) as stop:
        builder.main()
    assert stop.value.code == 2
    assert seen == {"options": {"postgresql_readonly": True}, "targets": ["43111", "36110"]}


def test_layer_page_reads_total_and_only_not_found_is_empty(monkeypatch):
    payloads = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json.dumps(payloads.pop(0)).encode("utf-8")

    monkeypatch.setattr(vworld_client.urllib.request, "urlopen", lambda req, timeout: Response())
    kwargs = dict(api_key="secret", domain="d", data="L", attr_filter="a:like:1%")
    feature = _feature("li_cd", RI_A, "리", 0)
    payloads.append(
        {
            "response": {
                "status": "OK",
                "record": {"total": "3"},
                "page": {"total": "2"},
                "result": {"featureCollection": {"type": "FeatureCollection", "features": [feature, {}]}},
            }
        }
    )
    got = vworld_client.fetch_layer_page(**kwargs)
    assert (got["total"], got["page_total"], got["raw_count"], len(got["features"])) == (3, 2, 2, 1)
    payloads.append({"response": {"status": "NOT_FOUND"}})
    assert vworld_client.fetch_layer_page(**kwargs)["total"] == 0
    payloads.append({"response": {"status": "ERROR"}})
    with pytest.raises(ValueError) as error:
        vworld_client.fetch_layer_page(**kwargs)
    assert "secret" not in str(error.value)


def test_compare_classifies_lost_added_and_fake_codes():
    ri = [f"43111310{n}" for n in range(21, 27)]
    r1, r2, r3, r4, gone, off = ri
    catalog = {r1: "ri", r2: "ri", r3: "ri", r4: "ri", gone: "ri", DONG: "dong"}
    new_nodes = {r1: "ri", r2: "ri", r3: "ri", r4: "ri", DONG: "dong"}

    def both(*pairs):
        return [row for a, b in pairs for row in ((a, b), (b, a))]

    old = both((r1, r2), (r1, r3), (r1, gone), (r1, off))
    new = both((r1, r2), (r2, r3), (r4, DONG), (r1, EUP))
    report = compare.compare_graphs(new_nodes=new_nodes, new_rows=new, old_rows=old, catalog=catalog)
    assert (report["ri_ri"]["kept"], report["ri_ri"]["lost"], report["ri_ri"]["added"]) == (1, 3, 1)
    assert report["ri_ri"]["lost_by_reason"] == {
        "inactive_in_catalog": 1,
        "node_not_collected": 1,
        "judgement_changed": 1,
        "other": 0,
    }
    assert report["added_by_type"]["dong-ri"] == 1
    assert report["fake_eupmyeon_codes"] == [EUP]
    assert report["integrity"]["new"]["asymmetric"] == 0
    scoped = compare.compare_graphs(
        new_nodes=new_nodes, new_rows=new, old_rows=old, catalog=catalog, scope={"99999"}
    )
    assert scoped["cross"]["new"]["pairs"] == 0
    assert compare.to_markdown(report)


def test_compare_reads_csv_with_or_without_header(tmp_path):
    for name, body in (("h.csv", "code,neighbor_code\n1,2\n"), ("n.csv", "1,2\n")):
        path = tmp_path / name
        path.write_text(body, encoding="utf-8")
        assert compare.read_edges_csv(path) == [("1", "2")]


# --- fix2: Codex 검수 재현 시나리오 ---


def _two_ri_pages(second):
    """리 2건을 한 쪽에 1건씩. second 가 2쪽 응답을 만든다."""

    def fetch(*, data, attr_filter, page, **kwargs):
        base = FakeVWorld(page_size=1)(data=data, attr_filter=attr_filter, page=page, **kwargs)
        if data == "LT_C_ADRI_INFO" and page == 2:
            return second(base)
        return base

    return fetch


def _not_found(_base):
    return {"features": [], "raw_count": 0, "total": 0, "page_total": 0}


def _first_page_again(_base):
    return FakeVWorld(page_size=1)(
        api_key="k", domain="d", data="LT_C_ADRI_INFO", attr_filter="li_cd:like:43111%", page=1
    )


@pytest.mark.parametrize(
    "second, reason",
    [
        (_not_found, "page_short:ri"),
        (_first_page_again, "page_repeat:ri"),
        (lambda base: {**base, "total": base["total"] + 1}, "total_changed:ri"),
    ],
)
def test_bad_later_page_is_incomplete_and_not_saved(tmp_path, second, reason):
    run = _build(tmp_path, _two_ri_pages(second), targets=["43111"])
    assert run["coverage_status"] == "incomplete"
    assert reason in _coverage(tmp_path)["sigungu"]["43111"]["reasons"]
    assert not (tmp_path / "raw" / "43111.json").exists()


def test_same_code_polygons_on_different_pages_are_kept(tmp_path):
    layers = _layers()
    layers[("LT_C_ADRI_INFO", "43111")].append(_feature("li_cd", RI_A, "에이리", 7))
    run = _build(tmp_path, FakeVWorld(layers, page_size=1), targets=["43111"])
    assert run["coverage_status"] == "complete"
    saved = json.loads((tmp_path / "raw" / "43111.json").read_text(encoding="utf-8"))
    assert len(saved["layers"]["ri"]["features"]) == 3
    assert _coverage(tmp_path)["sigungu"]["43111"]["duplicate_features"] == 1


def _save_raw(tmp_path):
    _build(tmp_path, FakeVWorld(), targets=["43111"])
    path = tmp_path / "raw" / "43111.json"
    return path, json.loads(path.read_text(encoding="utf-8"))


def _short_layer(record):
    ri = record["layers"]["ri"]
    ri.update(total=2, raw_count=1, complete=False, features=ri["features"][:1])
    return json.dumps(record)


def _duplicated_layer(record):
    ri = record["layers"]["ri"]
    ri["features"] = ri["features"][:1] * 2
    return json.dumps(record)


@pytest.mark.parametrize(
    "damage",
    [
        _short_layer,
        _duplicated_layer,
        lambda record: "{",
        lambda record: "[]",
        lambda record: json.dumps({**record, "layers": {"ri": record["layers"]["ri"]}}),
    ],
    ids=["valid_incomplete", "duplicated", "broken", "not_object", "one_layer"],
)
def test_damaged_raw_is_refetched(tmp_path, damage):
    path, record = _save_raw(tmp_path)
    path.write_text(damage(record), encoding="utf-8")
    fake = FakeVWorld()
    run = _build(tmp_path, fake, targets=["43111"])
    assert len(fake.calls) == 2 and run["coverage_status"] == "complete" and run["resumed_sigungu"] == 0
    row = _coverage(tmp_path)["sigungu"]["43111"]
    assert row["resume_invalid"]["resolved"] is True
    assert _coverage(tmp_path)["resume_invalid_unresolved"] == []


def test_damaged_raw_with_no_calls_left_is_incomplete(tmp_path):
    _build(tmp_path, FakeVWorld())
    (tmp_path / "raw" / "36110.json").write_text("{", encoding="utf-8")
    fake = FakeVWorld()
    run = _build(tmp_path, fake, max_calls=0)
    coverage = _coverage(tmp_path)
    assert fake.calls == [] and run["coverage_status"] == "incomplete"
    assert coverage["resume_invalid_unresolved"] == ["36110"]
    assert coverage["sigungu"]["36110"]["reasons"] == ["resume_invalid", "call_limit"]
    assert coverage["sigungu"]["43111"]["status"] == "complete" and run["resumed_sigungu"] == 1


def test_collapsed_geometry_is_unusable(tmp_path):
    layers = _layers()
    flat = [[[127.02, 36.0], [127.021, 36.0], [127.022, 36.0], [127.02, 36.0]]]
    layers[("LT_C_ADRI_INFO", "43111")][0]["geometry"] = {"type": "Polygon", "coordinates": flat}
    run = _build(tmp_path, FakeVWorld(layers), targets=["43111"])
    row = _coverage(tmp_path)["sigungu"]["43111"]
    assert run["coverage_status"] == "incomplete"
    assert "geometry_unusable" in row["reasons"] and row["geometry_unusable"] == [RI_A]
    assert _coverage(tmp_path)["geometry_unusable"] == [RI_A]
    assert RI_A not in {r["code"] for r in _rows(tmp_path / "nodes.csv")}


def test_outputs_share_run_id_and_abort_keeps_previous_generation(tmp_path):
    first = _build(tmp_path, FakeVWorld())
    assert _coverage(tmp_path)["run_id"] == first["run_id"]
    for name in ("nodes.csv", "edges.csv"):
        assert {r["run_id"] for r in _rows(tmp_path / name)} == {first["run_id"]}
        assert first["files"][name] == builder.file_sha256(tmp_path / name)
    before = (tmp_path / "edges.csv").read_bytes()

    def interrupted(**kwargs):
        raise KeyboardInterrupt

    (tmp_path / "raw" / "36110.json").write_text("{", encoding="utf-8")
    with pytest.raises(KeyboardInterrupt):
        _build(tmp_path, interrupted)
    run = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    assert run["status"] == "aborted" and run["run_id"] != first["run_id"]
    assert (tmp_path / "edges.csv").read_bytes() == before
    result = ready.evaluate(tmp_path, catalog={RI_A: "ri"}, old_rows=[(RI_A, RI_B)])
    assert not result["ready"] and any(r.startswith("run: status=aborted") for r in result["reasons"])


# --- fix2: 교체 전 검사 ---

_CATALOG = {DONG: "dong", GA: "dong", SEJONG: "dong", RI_A: "ri", RI_B: "ri", RETIRED_DONG: "dong"}
_OLD = [(RI_A, RI_B), (RI_B, RI_A)]


def _national(tmp_path, layers=None):
    builder.build_to_files(
        FakeCatalog(ACTIVE | {RETIRED_DONG}),
        out_dir=tmp_path,
        targets=None,
        sido=None,
        api_key="k",
        domain="d",
        fetch_page=FakeVWorld(layers),
        sleep=lambda _s: None,
    )


def _gate(path, **kwargs):
    kwargs.setdefault("old_rows", _OLD)
    return ready.evaluate(path, catalog=_CATALOG, **kwargs)


def test_gate_ready_for_full_run_with_allowed_exclusion(tmp_path):
    _national(tmp_path)
    result = _gate(tmp_path)
    assert result["ready"], result["reasons"]
    assert result["counts"]["lost_ri_ri"] == 0


def test_gate_rejects_partial_scope(tmp_path):
    _build(tmp_path, FakeVWorld())
    reasons = _gate(tmp_path)["reasons"]
    assert any(r.startswith("scope: partial") for r in reasons)
    assert any("빠진 시군구" in r for r in reasons)
    assert any(r.startswith("exclusions:") for r in reasons)


def test_gate_catalog_delta_and_lost_edges_use_limits(tmp_path):
    layers = _layers()
    layers[("LT_C_ADRI_INFO", "43111")][1] = _feature("li_cd", "4311131029", "다른리", 3)
    _national(tmp_path, layers)
    assert _coverage(tmp_path)["status"] == "complete_with_exclusions"  # 시군구 상태는 그대로
    result = _gate(tmp_path)
    assert not result["ready"]
    assert {r.split(":")[0] for r in result["reasons"]} == {"lost_ri_ri", "code_diff"}
    assert _gate(tmp_path, max_lost_ri_ri=1, max_code_diff=2)["ready"]


def test_gate_rejects_mixed_generation_and_unreadable(tmp_path):
    _national(tmp_path)
    path = tmp_path / "edges.csv"
    path.write_text(path.read_text(encoding="utf-8") + "1,2,other\n", encoding="utf-8")
    reasons = _gate(tmp_path)["reasons"]
    assert any("edges.csv 내용" in r for r in reasons) and any("edges.csv 의 run_id" in r for r in reasons)
    assert not _gate(tmp_path, old_rows=[])["ready"]
    (tmp_path / "coverage.json").write_text("{", encoding="utf-8")
    assert _gate(tmp_path)["reasons"][0].startswith("unreadable:")
