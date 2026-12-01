"""AI-MODEL-001 FieldNote 이미지 비교. pytest가 수집하지 않는다.

공개 사진만 쓴다. 고객·운영 사진은 쓰지 않는다. 키는 출력하지 않는다.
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
OUT = Path(r"D:\tmp\ai-model-fieldnote.jsonl")

# 파일 설명에서 미리 적은 기대. 모델 답을 보고 고치지 않는다.
SAMPLES = [
    ("land-buildings", "Vacant_land_surrounded_by_NEC_buildings_3.jpg.jpg", ["공지", "나대지", "토지", "빈", "대지"]),
    ("excavator", "Blmexcavsm.jpg.jpg", ["굴삭", "굴착", "중기", "포클레인", "excavator"]),
    ("tower", "The_Rhodes-Haverty_Building_Atlanta_GA_(47474417421).jpg.jpg", ["건물", "빌딩", "고층"]),
    ("old-building", "Abandoned_City_Buildings_(Unsplash).jpg.jpg", ["건물", "폐", "창고"]),
    ("office", "Dulles_State_Office_Building_Exterior_-_Playground.jpg.jpg", ["건물", "사무", "관공"]),
    ("house", "Newly_developed_single-family_home_in_northern_Germany.jpg.jpg", ["주택", "단독", "집"]),
    ("warehouse", "FMIB_44712_Salmon_Warehouse_Exterior_view_of_the_fireproof_warehouse_of_the_Apex.jpg", ["창고", "공장", "건물"]),
    ("tractor", "YuMZ-6KL_tractor_2011_G1.jpg.jpg", ["트랙터", "농기계", "기계"]),
    ("empty-lot", "The_empty_lot_where_the_house_of_Hans_Egede_stood_in_the_18th_century_on_the_isl.jpg", ["공지", "나대지", "빈", "터", "토지"]),
]
COMBOS = [
    ("gpt-5-mini", "low"),
    ("gpt-6-luna", "low"),
    ("gpt-6.1-terra", "low"),
    ("gpt-6.1-terra", "medium"),
    ("gpt-6.2-sol", "low"),
    ("gpt-6.2-sol", "medium"),
]


def load_env(path: Path) -> None:
    for line in path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def main() -> int:
    os.environ["AI_MONTHLY_CALL_LIMIT"] = "0"
    os.environ["AI_MONTHLY_BUDGET_KRW"] = "0"
    os.environ["AI_USAGE_LOG_DIR"] = r"D:\tmp\ai-model-001-usage"
    load_env(ENV)
    print("key_present", bool(os.environ.get("OPENAI_API_KEY", "").strip()), flush=True)
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from app.ai.model_caps import chat_params
    from app.config import settings
    from app.platform.fieldnote_ai_prompts import _system, _user_content

    done = set()
    if OUT.is_file():
        for line in OUT.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                done.add((row["model"], row["effort"], row["id"]))
    system = _system("short")
    for model, effort in COMBOS:
        for sample_id, filename, expected in SAMPLES:
            if (model, effort, sample_id) in done:
                print("skip", model, sample_id, flush=True)
                continue
            path = IMG / filename
            encoded = base64.b64encode(path.read_bytes()).decode("ascii")
            data_url = "data:image/jpeg;base64," + encoded
            user = _user_content("현장 사진", [data_url], "low")
            body = {"model": model, "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ]}
            body.update(chat_params(model, effort=effort, temperature=0.15, max_tokens=4000))
            started = time.perf_counter()
            req = Request(
                "https://api.openai.com/v1/chat/completions",
                data=json.dumps(body).encode("utf-8"),
                headers={"Authorization": "Bearer " + settings.openai_api_key.strip(), "Content-Type": "application/json"},
                method="POST",
            )
            row = {"model": model, "effort": effort, "id": sample_id, "expected": expected, "file": filename}
            try:
                with urlopen(req, timeout=120) as res:
                    data = json.loads(res.read().decode("utf-8"))
                usage = data.get("usage") or {}
                details = usage.get("prompt_tokens_details") or {}
                completion = usage.get("completion_tokens_details") or {}
                text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                parsed = None
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    parsed = None
                row.update({
                    "seconds": round(time.perf_counter() - started, 2),
                    "served_model": data.get("model"),
                    "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                    "cached_tokens": int(details.get("cached_tokens") or 0),
                    "completion_tokens": int(usage.get("completion_tokens") or 0),
                    "reasoning_tokens": int(completion.get("reasoning_tokens") or 0),
                    "answer": text,
                    "json_ok": isinstance(parsed, dict),
                    "has_name": isinstance(parsed, dict) and bool(parsed.get("primary_name") or parsed.get("object_kind")),
                    "keyword_hit": any(word in text for word in expected),
                    "error": "",
                })
            except Exception as exc:
                row.update({
                    "seconds": round(time.perf_counter() - started, 2),
                    "answer": "", "json_ok": False, "has_name": False, "keyword_hit": False,
                    "error": type(exc).__name__,
                    "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0,
                })
            with OUT.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(model, effort, sample_id, row.get("json_ok"), row.get("keyword_hit"), row["seconds"], flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
