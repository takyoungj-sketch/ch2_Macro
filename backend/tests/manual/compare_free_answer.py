"""AI-CTX-002 로컬 비교. pytest가 수집하지 않는다. 운영 서비스에서 실행하지 않는다.

개발용 .env의 키를 읽되 값은 출력하지 않는다. 모델은 운영과 같은 terra low.
사용: python backend/tests/manual/compare_free_answer.py --backend <backend 경로> --label main --out <json>
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path


def load_env(path: Path) -> bool:
    if not path.is_file():
        return False
    for line in path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return True


FACTS = {
    "y_hat": 70625.4,
    "pi_lower": 38645.2,
    "pi_upper": 102605.6,
    "ci_lower": 61640.1,
    "ci_upper": 79610.6,
    "interval_level": 0.8,
    "n": 50,
    "regression_n": 50,
    "response_scale": "log",
    "adj_r_squared": 0.695,
    "extrapolation_level": 0,
    "y_hat_suppressed": False,
    "nonpositive_estimate": False,
    "negative_lower_bound": False,
    "duan_factor": 1.083,
    "continuous_assessments": [{
        "name": "gross_area",
        "label": "연면적",
        "value": 180,
        "min": 40.2,
        "max": 800.6,
        "level": 0,
    }],
    "warnings": ["semi-log — 금액만 log (극단 외삽 주의)"],
    "scope_label": "대소읍",
    "admin_level": "eupmyeondong",
}

QUESTIONS = [
    ("1", "평당 적정가가 얼마지?"),
    ("2", "지금 회귀식의 결과에 대해 해석바람"),
    ("5", "지금 네가 보는 정보는 어느정도지? 회귀계수값을 보지 못하나?"),
    ("6", "탐색 cs-mape 와 확인 cv-mape, 학습 mape 가 각각 무슨 차이지? 서로 차이가 큰 이유는?"),
    ("7", "지금 회귀식을 평가해줘. 실제 활용가능한지?"),
    ("S1", "지금 범위 수준이 몇 %야?"),
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--env", default=r"D:\ch2\ch2_Macro\backend\.env")
    args = parser.parse_args()
    if not load_env(Path(args.env)):
        print("env_missing")
        return 2
    os.environ["OPENAI_MODEL_MACRO_CHAT"] = "gpt-6.1-terra"
    os.environ["AI_REASONING_EFFORT_MACRO_CHAT"] = "low"
    os.environ["AI_USAGE_LOG_DIR"] = r"D:\ch2\_agent_tmp\cursor-ai\usage"
    print("key_present", bool(os.environ.get("OPENAI_API_KEY", "").strip()))
    sys.path.insert(0, str(Path(args.backend).resolve()))
    from app.ai.dialogue import answer_land
    from app.ai.schemas import AiChatRequest, AiContext
    from app.ai.sessions import get_or_create
    import app.ai.dialogue as dialogue
    import app.ai.llm as llm

    found = {}
    original = dialogue.finish_question

    def wrapped(question, response=None):
        found["validation"] = question.validation
        found["llm_calls"] = question.llm_calls
        return original(question, response)

    dialogue.finish_question = wrapped
    context = AiContext(
        app="built",
        panel="PredictionCard",
        purpose="prediction",
        scope={"region_label": "대소읍", "asset_type": "commercial"},
        facts=FACTS,
    )
    rows = []
    calls = 0
    for qid, message in QUESTIONS:
        found.clear()
        row = {"id": qid, "label": args.label, "question": message, "model": ""}
        try:
            response = answer_land(AiChatRequest(message=message, context=context), get_or_create(None))
            calls += int(found.get("llm_calls") or 0)
            row.update({
                "validation": found.get("validation", "none"),
                "llm_calls": found.get("llm_calls"),
                "model": llm.last_call.get("requested_model", ""),
                "route": response.route,
                "error_code": response.error_code,
                "answer": response.answer,
            })
        except Exception as exc:
            row.update({
                "validation": "error",
                "llm_calls": found.get("llm_calls"),
                "route": "",
                "error_code": type(exc).__name__,
                "answer": traceback.format_exc().splitlines()[-1][:300],
            })
        rows.append(row)
        print(f"{args.label} {qid} {row['validation']} calls={row.get('llm_calls')} total={calls}", flush=True)
        if calls > 25:
            print("call_cap")
            break
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", args.out, "llm_calls", calls)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
