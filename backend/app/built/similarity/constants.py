"""SIM-003 비교 규칙과 응답에 공개되는 상수."""

ENGINE_VERSION = "sim-v1"
MAX_ROWS = 5_000
SUBJECT_FIELDS = {
    "land_area": "land_area",
    "gross_area": "gross_area",
    "land_price": "assessed_land_price",
    "age": "age",
    "zone": "zone_type",
    "road_grade": "road_width_label",
    "use": "building_use",
    "structure": "structure_group",
    "road_name": "road_name",
}
DEFAULT_WEIGHTS = dict.fromkeys(SUBJECT_FIELDS, 1)
WEIGHT_LEVELS = (0.5, 1, 2)

CAPS = {"land_price": 2.0, "land_area": 3.0, "gross_area": 3.0, "age_years": 30}
AREA_RATIO = (0.5, 2.0)
COVERAGE_MIN = 0.8
# Score colors 80/60 belong to the presentation layer.
ROAD_GRADES = {"8m미만": 0, "12m미만": 1, "25m미만": 2, "25m이상": 3}
USE_GROUPS = (("제1종근린생활", "제2종근린생활"), ("단독", "다가구"))
STRUCTURE_CODES = ("RC", "SRC", "철골", "벽돌", "블록", "목", "기타")
STRUCTURE_GROUPS = (("RC", "SRC", "철골"), ("벽돌", "블록"))
ZONE_CATEGORIES = {
    "주거": "주거",
    "상업": "상업",
    "공업": "공업",
    "녹지": "녹지",
    "관리": "관리",
    "농림": "농림",
    "자연환경보전": "자연환경",
}
