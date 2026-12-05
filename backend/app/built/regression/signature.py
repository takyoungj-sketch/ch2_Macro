"""Stable built regression signature input columns.

Diagnostic-only columns must not change the model/data signature.  This list
matches the columns available to the built regression frame before IMP-009's
diagnostic columns were added.
"""

BUILT_REGRESSION_SIGNATURE_COLUMNS = (
    "transaction_id",
    "price",
    "gross_area",
    "land_area",
    "building_age",
    "building_age_from_ledger",
    "road_code",
    "road_width_label",
    "zone_type",
    "building_use",
    "asset_type",
    "contract_year",
    "addr1",
    "addr2",
    "addr3",
    "addr4",
    "addr5",
    "sigungu_code",
    "eupmyeondong_code",
    "beopjungri_code",
    "is_partial_ownership",
    "structure_group",
    "approve_year",
    "assessed_land_price",
    "assessed_land_price_year",
    "match_tier",
    "match_rule",
)
