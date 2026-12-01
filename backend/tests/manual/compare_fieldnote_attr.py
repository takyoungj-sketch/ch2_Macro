"""앱 단문 문장으로 사진 속성이 몇 개 표시되는지 다시 잰다.

공개 사진만 쓴다. 키는 출력하지 않는다. pytest가 수집하지 않는다.
"""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from urllib.request import Request, urlopen

ENV = Path(r"D:\ch2\ch2_Macro\backend\.env")
IMG = Path(r"D:\tmp\ai-model-fieldnote")
OUT = Path(r"D:\tmp\ai-model-fieldnote-attr.jsonl")

SAMPLES = [
    ("land-buildings", "Vacant_land_surrounded_by_NEC_buildings_3.jpg.jpg"),
    ("excavator", "Blmexcavsm.jpg.jpg"),
    ("tower", "The_Rhodes-Haverty_Building_Atlanta_GA_(47474417421).jpg.jpg"),
    ("old-building", "Abandoned_City_Buildings_(Unsplash).jpg.jpg"),
    ("office", "Dulles_State_Office_Building_Exterior_-_Playground.jpg.jpg"),
    ("house", "Newly_developed_single-family_home_in_northern_Germany.jpg.jpg"),
    ("warehouse", "FMIB_44712_Salmon_Warehouse_Exterior_view_of_the_fireproof_warehouse_of_the_Apex.jpg"),
    ("tractor", "YuMZ-6KL_tractor_2011_G1.jpg.jpg"),
    ("empty-lot", "The_empty_lot_where_the_house_of_Hans_Egede_stood_in_the_18th_century_on_the_isl.jpg"),
]
MODELS = ["gpt-5-mini", "gpt-6-luna", "gpt-6.1-terra"]


def load_env(path: Path) -> None:
    for line in path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def app_short_user() -> str:
    example = json.dumps(
        {
            "object_kind": "building",
            "object_kind_label": "건물",
            "primary_name": "경량철골 단층 창고",
            "summary": "칼라강판 외장 단층 창고로 보임.",
            "attributes": [
                {"key": "structure", "label": "구조", "value": "경량철골"},
                {"key": "exterior", "label": "외장재", "value": "칼라강판"},
                {"key": "use", "label": "용도", "value": "창고"},
            ],
            "alternates": [],
            "uncertainty_note": "",
            "next_check": "",
            "reasoning": "외장·개구부 형태",
        },
        ensure_ascii=False,
        indent=2,
    )
    lines = [
        "역할: 감정평가·현장조사 보조. **단문 모드** — 조사표에 바로 적을 핵심만.",
        "구글 렌즈식 웹 상품검색 금지. 분류·표기명·핵심 속성에만 집중.",
        "",
        "[절대 금지] '수목이다', '기계다', '건물이다'처럼 상위 범주만 말하지 마라.",
        "",
        "[필수 — 짧게]",
        "- object_kind / object_kind_label",
        "- primary_name: 구체 이름(예: 소나무(추정), 경량철골 단층 창고)",
        "- attributes: **최대 4개**, 사진에 보이는 핵심만(없으면 [])",
        "- summary: **한 문장** 또는 빈 문자열",
        "- alternates: 가능하면 []. 확신 낮을 때만 1개",
        '- uncertainty_note / next_check / reasoning: 필요할 때만 한 줄, 아니면 ""',
        "",
        "[종류별 attributes 힌트 — 해당 시 2~4개만]",
        "- 수목: species_hint, leaf, bark",
        "- 기계: equipment_type, brand, model",
        "- 건물: structure, exterior, use (층수·지붕은 보일 때만)",
        "",
        "[OCR] 오인식 가능. 사진 우선. 명판·모델명이 있으면 primary_name·attributes에 반영.",
        "- 사진 #1 OCR: (추출된 글자 없음)",
        "",
        "[object_kind] tree | machine | building | land | facility | defect | document | other | unclear",
        "",
        "출력: JSON 한 개만. 한국어. 군더더기 서술 금지.",
        "요청 형식 예시:",
        example,
        "",
        "사진 정보:",
        "- 사진 #1: GPS 없음",
        "",
        "메모: 없음",
    ]
    return "\n".join(lines)


def _text_of(item: dict, *keys: str) -> str:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def display_count(content: str) -> int:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return 0
    if not isinstance(parsed, dict):
        return 0
    if "attributes" in parsed:
        value = parsed["attributes"]
    elif "attrs" in parsed:
        value = parsed["attrs"]
    else:
        return 0
    if not isinstance(value, list):
        return 0
    count = 0
    for item in value[:12]:
        if not isinstance(item, dict):
            continue
        label = _text_of(item, "label", "name", "key", "id")
        shown = _text_of(item, "value", "text")
        if label and shown:
            count += 1
    return count


def shape_of(content: str) -> str:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return "json-아님"
    if not isinstance(parsed, dict):
        return "객체-아님"
    if "attributes" in parsed:
        value = parsed["attributes"]
    elif "attrs" in parsed:
        value = parsed["attrs"]
    else:
        value = None
    if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
        kind = "객체배열"
    elif isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        kind = "문자열목록"
    elif isinstance(value, list):
        kind = "목록"
    elif isinstance(value, dict):
        kind = "객체"
    elif isinstance(value, str):
        kind = "문자열"
    elif value is None:
        kind = "없음"
    else:
        kind = type(value).__name__
    extra = [key for key in parsed if key not in {
        "object_kind", "object_kind_label", "category", "primary_name", "summary", "overview",
        "attributes", "attrs", "alternates", "uncertainty_note", "next_check", "reasoning", "evidence",
    }]
    if extra and kind in {"없음", "문자열", "객체"}:
        return kind + "+평평한키"
    return kind


def main() -> int:
    os.environ["AI_MONTHLY_CALL_LIMIT"] = "0"
    os.environ["AI_MONTHLY_BUDGET_KRW"] = "0"
    os.environ["AI_USAGE_LOG_DIR"] = r"D:\tmp\ai-model-001-usage"
    os.environ["AI_SUBSCRIPTION_QUOTA_ENABLED"] = "false"
    load_env(ENV)
    print("key_present", bool(os.environ.get("OPENAI_API_KEY", "").strip()), flush=True)
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from app.ai.model_caps import chat_params
    from app.config import settings
    from app.platform.fieldnote_ai_prompts import _system, _user_content, normalize_photo_content

    done = set()
    if OUT.is_file():
        for line in OUT.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                done.add((row["model"], row["id"]))
    user_text = app_short_user()
    system = _system("short")
    for model in MODELS:
        for sample_id, filename in SAMPLES:
            if (model, sample_id) in done:
                print("skip", model, sample_id, flush=True)
                continue
            encoded = base64.b64encode((IMG / filename).read_bytes()).decode("ascii")
            user = _user_content(user_text, ["data:image/jpeg;base64," + encoded], "low")
            body = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "response_format": {"type": "json_object"},
            }
            body.update(chat_params(model, effort="low", temperature=0.15, max_tokens=4000))
            started = time.perf_counter()
            req = Request(
                "https://api.openai.com/v1/chat/completions",
                data=json.dumps(body).encode("utf-8"),
                headers={
                    "Authorization": "Bearer " + settings.openai_api_key.strip(),
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            row = {"model": model, "effort": "low", "id": sample_id, "file": filename}
            try:
                with urlopen(req, timeout=120) as res:
                    data = json.loads(res.read().decode("utf-8"))
                text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                usage = data.get("usage") or {}
                normalized = normalize_photo_content(text)
                row.update({
                    "seconds": round(time.perf_counter() - started, 2),
                    "served_model": data.get("model"),
                    "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                    "completion_tokens": int(usage.get("completion_tokens") or 0),
                    "shape": shape_of(text),
                    "before": display_count(text),
                    "after": display_count(normalized),
                    "answer": text,
                    "error": "",
                })
            except Exception as exc:
                detail = ""
                if hasattr(exc, "read"):
                    detail = exc.read().decode("utf-8", errors="replace")[:180]
                row.update({
                    "seconds": round(time.perf_counter() - started, 2),
                    "shape": "", "before": None, "after": None, "answer": "",
                    "error": type(exc).__name__ + " " + str(getattr(exc, "code", "")) + " " + detail,
                })
            with OUT.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(model, sample_id, row.get("shape"), row.get("before"), row.get("after"), row.get("error"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
