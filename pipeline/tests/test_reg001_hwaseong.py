from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import psycopg2
from oneoff.reg001_hwaseong import (
    AUXILIARY_UNRESOLVED_EXPECTED,
    DEFAULT_BASELINE,
    DEFAULT_MASTER,
    NEW_CODES,
    OLD_DONGS,
    ONE_TO_ONE,
    build_update_ledger_statement,
    connect,
    auxiliary_split_total,
    ensure_apply_guards,
    land_hash_for_row,
    parse_master,
    target_code_for_label,
    validate_mapping,
)


class Reg001HwaseongTests(unittest.TestCase):
    def test_old_dong_mapping_has_25_rows_and_26_targets(self) -> None:
        self.assertEqual(len(OLD_DONGS), 25)
        self.assertEqual(len(NEW_CODES), 26)
        self.assertEqual(len(ONE_TO_ONE), 24)
        self.assertIn("4159011800", OLD_DONGS)
        self.assertEqual(OLD_DONGS["4159012900"][1], "4159711500")

    def test_active_split(self) -> None:
        self.assertEqual(target_code_for_label("4159011800", "병점"), "4159510300")
        self.assertEqual(target_code_for_label("4159011800", "동탄"), "4159710100")
        self.assertIsNone(target_code_for_label("4159011800", None))
        self.assertEqual(target_code_for_label("4159011600", None), "4159510100")

    def test_apply_guard_requires_manifest_and_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(RuntimeError):
                ensure_apply_guards(root / "MANIFEST.txt", root / "baseline.json")
            (root / "MANIFEST.txt").write_text("manifest\n", encoding="utf-8")
            (root / "baseline.json").write_text("{}\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "MANIFEST header"):
                ensure_apply_guards(root / "MANIFEST.txt", root / "baseline.json")

    def test_apply_default_baseline_is_outside_product_repo(self) -> None:
        self.assertEqual(
            DEFAULT_BASELINE,
            Path(r"D:\ch2\_db_backup\reg-001\baseline_pre.json"),
        )

    def test_master_names_match_all_targets(self) -> None:
        master = parse_master(DEFAULT_MASTER)
        validate_mapping(master)
        self.assertEqual(len([code for code in NEW_CODES if master[code].status == "존재"]), 26)

    def test_land_hash_uses_shared_transaction_hash_module(self) -> None:
        from transaction_hash import hash_from_series

        row = {
            "beopjungri_code": "4159510100",
            "contract_year": 2026,
            "contract_month": 10,
            "contract_date": None,
            "lot_display": "1-2",
            "area_sqm": "10",
            "total_price_10k": "20",
            "is_cancelled": False,
        }
        self.assertEqual(land_hash_for_row(row), hash_from_series(row))

    def test_update_sql_mogrify_is_column_major_and_label_safe(self) -> None:
        port = os.environ.get("REG001_TEST_PORT")
        if not port:
            self.skipTest("REG001_TEST_PORT is not set")
        conn = psycopg2.connect(
            host="127.0.0.1",
            port=int(port),
            dbname="postgres",
            user="postgres",
        )
        try:
            statement, params = build_update_ledger_statement(
                conn,
                "built_transactions",
                {
                    "sido_code",
                    "sigungu_code",
                    "eupmyeondong_code",
                    "beopjungri_code",
                    "addr1",
                    "addr2",
                    "addr3",
                    "addr4",
                    "addr5",
                    "mapping_notes",
                },
            )
            self.assertIsNotNone(statement)
            assert statement is not None
            rendered = conn.cursor().mogrify(
                statement.as_string(conn), params
            ).decode("utf-8")
            self.assertIn("strpos", rendered)
            self.assertNotIn("%병점%", rendered)
            self.assertIn(
                '"sido_code"=CASE WHEN btrim("beopjungri_code"::text) = '
                "'4159011600' THEN '41'",
                rendered,
            )
            self.assertIn(
                '"sigungu_code"=CASE WHEN btrim("beopjungri_code"::text) = '
                "'4159011600' THEN '41595'",
                rendered,
            )
            self.assertIn(
                '"eupmyeondong_code"=CASE WHEN btrim("beopjungri_code"::text) = '
                "'4159011600' THEN '41595101'",
                rendered,
            )
            self.assertIn(
                '"beopjungri_code"=CASE WHEN btrim("beopjungri_code"::text) = '
                "'4159011600' THEN '4159510100'",
                rendered,
            )
            self.assertEqual(params[0:2], ["4159011600", "41"])
            self.assertEqual(params[48:50], ["41", "41"])
            self.assertEqual(params[50:52], ["4159011600", "41595"])
        finally:
            conn.close()

    def test_connect_rejects_non_local_host(self) -> None:
        with patch.dict(
            os.environ,
            {"CH2_REG001_DB_HOST": "db.example.invalid"},
            clear=False,
        ):
            with self.assertRaisesRegex(RuntimeError, "non-local database host"):
                connect("land_stats", read_only=True, timeout_ms=0)

    def test_connect_rejects_pg_environment_overrides(self) -> None:
        with patch.dict(
            os.environ,
            {"PGHOSTADDR": "10.0.0.5", "PGSERVICE": "production"},
            clear=False,
        ):
            with self.assertRaisesRegex(RuntimeError, "PGHOSTADDR/PGSERVICE"):
                connect("land_stats", read_only=True, timeout_ms=0)

    def test_auxiliary_split_expectation_allows_unlabelled_rows(self) -> None:
        self.assertEqual(
            auxiliary_split_total(
                {"byeongjeom": None, "dongtan": None, "unlabelled": 2}
            ),
            2,
        )
        self.assertEqual(AUXILIARY_UNRESOLVED_EXPECTED["builder_master"], 0)
        self.assertEqual(AUXILIARY_UNRESOLVED_EXPECTED["commercial_clusters"], 0)
        self.assertEqual(AUXILIARY_UNRESOLVED_EXPECTED["rent_building_key_c2_units"], 2)

    def test_new_code_opposite_label_conflict_regression(self) -> None:
        port = os.environ.get("REG001_TEST_PORT")
        if not port:
            self.skipTest("REG001_TEST_PORT is not set")
        from oneoff.reg001_hwaseong import auxiliary_metrics, table_columns

        conn = psycopg2.connect(
            host="127.0.0.1",
            port=int(port),
            dbname=os.environ.get("REG001_TEST_DB", "collective_stats"),
            user="postgres",
        )
        try:
            columns = table_columns(conn, "builder_master")
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id FROM builder_master
                    WHERE sigungu_name LIKE '%병점%' AND btrim(beopjungri_code::text) LIKE '415901%%'
                    LIMIT 1
                    """
                )
                byeongjeom_id = cur.fetchone()[0]
                cur.execute(
                    """
                    SELECT id FROM builder_master
                    WHERE sigungu_name LIKE '%동탄%' AND btrim(beopjungri_code::text) LIKE '415901%%'
                    LIMIT 1
                    """
                )
                dongtan_id = cur.fetchone()[0]
                cur.execute(
                    "UPDATE builder_master SET beopjungri_code = '4159510100' WHERE id = %s",
                    (byeongjeom_id,),
                )
                cur.execute(
                    "UPDATE builder_master SET beopjungri_code = '4159710200' WHERE id = %s",
                    (dongtan_id,),
                )
            self.assertEqual(auxiliary_metrics(conn, "builder_master", columns)["label_code_conflicts"], 0)
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE builder_master SET beopjungri_code = '4159710100' WHERE id = %s",
                    (byeongjeom_id,),
                )
            self.assertEqual(auxiliary_metrics(conn, "builder_master", columns)["label_code_conflicts"], 1)
        finally:
            conn.rollback()
            conn.close()


if __name__ == "__main__":
    unittest.main()
