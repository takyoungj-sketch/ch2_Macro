# -*- coding: utf-8 -*-
"""upper_stats 연도별 쿼리 — canonical eup → historical ledger prefix (D-028)."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from app.region_canonical import build_history_snapshot, expand_to_ledger_codes_pure
from app.routers.upper_stats import _ledger_codes_for_level, _tx_where_for_level


class TestUpperStatsLedgerExpand(unittest.TestCase):
    def test_daeso_canonical_includes_historical_eup_prefix(self):
        snap = build_history_snapshot([("4377034026", "4377025626", "code_reissue")])
        expanded = expand_to_ledger_codes_pure(snap, ["43770256"])
        prefixes = sorted({c[:8] for c in expanded if len(c) >= 8})
        self.assertIn("43770256", prefixes)
        self.assertIn("43770340", prefixes)

    def test_ledger_codes_for_level_eupmyeondong(self):
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [
            MagicMock(from_code="4377034026", to_code="4377025626", change_type="code_reissue"),
        ]
        prefixes, old_codes = _ledger_codes_for_level(conn, "eupmyeondong", "43770256")
        self.assertIn("43770256", prefixes)
        self.assertIn("43770340", prefixes)

    def test_tx_where_uses_code_ranges_for_expanded_codes(self):
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [
            MagicMock(from_code="4377034026", to_code="4377025626", change_type="code_reissue"),
        ]
        where, params = _tx_where_for_level(conn, "eupmyeondong", "43770256")
        self.assertEqual(
            where,
            "(beopjungri_code BETWEEN :txa0 AND :txb0 OR beopjungri_code BETWEEN :txa1 AND :txb1)",
        )
        self.assertEqual(
            params,
            {
                "txa0": "4377025600", "txb0": "4377025699",
                "txa1": "4377034000", "txb1": "4377034099",
            },
        )


if __name__ == "__main__":
    unittest.main()
