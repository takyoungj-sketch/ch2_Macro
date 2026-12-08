from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from oneoff.reg001_hwaseong import (
    DEFAULT_BASELINE,
    DEFAULT_MASTER,
    NEW_CODES,
    OLD_DONGS,
    ONE_TO_ONE,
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


if __name__ == "__main__":
    unittest.main()
