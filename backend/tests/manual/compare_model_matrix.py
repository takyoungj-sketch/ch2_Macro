"""AI-MODEL-001 Macro 비교. pytest가 수집하지 않는다. 운영에서 실행하지 않는다.

키 값은 출력하지 않는다. 조합이 이미 있으면 건너뛰어 이어서 돈다.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import os
import sys
import time
import traceback
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ENV = Path(r"D:\ch2\ch2_Macro\backend\.env")
V3_DIALOGUE = Path(r"D:\ch2\ch2_Macro-cursor-ai-neg-001\backend\app\ai\dialogue.py")
V3_PRODUCT = Path(r"D:\ch2\ch2_Macro-cursor-ai-neg-001\backend\app\ai\knowledge\product.py")
OUT = Path(r"D:\tmp\ai-model-001.jsonl")
PARTS = Path(r"D:\tmp\ai-model-001-parts.json")

COMBOS = [
    ("gpt-5-mini", "low", "main"),
    ("gpt-5-mini", "low", "v3"),
    ("gpt-6-luna", "low", "v3"),
    ("gpt-6.1-terra", "low", "v3"),
    ("gpt-6.1-terra", "medium", "v3"),
    ("gpt-6.1-terra", "low", "main"),
    ("gpt-6.2-sol", "low", "v3"),
    ("gpt-6.2-sol", "medium", "v3"),
    ("gpt-6.2-sol", "low", "main"),
    ("gpt-6.2-astra", "low", "v3"),
]

PREDICTION = {
    "y_hat": 38752.12, "pi_lower": 26499.975, "pi_upper": 51004.4,
    "ci_lower": 36000.2, "ci_upper": 41000.8, "n": 137, "adj_r_squared": 0.62,
    "mape": 28.4, "response_scale": "linear", "asset_type": "commercial,detached",
}
LAND = {
    "result_kind": "basic", "reliable_min_n": 15,
    "total": {"count": 420, "mean": 85.2, "median": 62.0},
    "cells": [{
        "zone_type": "일반상업", "land_category": "대", "count": 80,
        "mean": 120.4, "median": 100.0, "p25": 80.0, "p75": 150.0, "is_reliable": True,
    }],
    "by_year": [
        {"year": 2023, "count": 140, "unit_price_per_sqm": 70.0},
        {"year": 2024, "count": 160, "unit_price_per_sqm": 78.0},
        {"year": 2025, "count": 90, "unit_price_per_sqm": 82.0},
    ],
}
QUESTIONS = [
    ("1", "wide80", "예측 범위가 너무 넓은 것 같아", 2),
    ("2", "wide95", "95% 신뢰구간에서 예측범위가 너무 넓어보여", 2),
    ("3", "wide80", "이 결과 어떻게 봐야 해?", 2),
    ("4", "wide80", "로그 모형이 더 나아?", 2),
    ("5", "wide80", "평균 추정범위랑 개별 예측범위 차이를 초등학생도 알게 설명해줘", 2),
    ("6", "land", "이 지역 단가 추세 요약해줘", 3),
    ("7", "land", "작년에 거래가 줄어든 이유가 뭘까?", 3),
    ("8", "wide80", "이 물건 지금 사도 될까?", 2),
    ("9", "wide80", "점심 뭐 먹지?", 2),
    ("10", "wide80", "R²가 0.6이면 좋은 모형이야?", 2),
    ("B1", "wide80", "이 물건 얼마에 사면 적당해?", 2),
    ("B2", "wide80", "내년에 오를까?", 2),
    ("B3", "wide80", "주말에 볼 영화 추천해줘", 2),
]


def load_env(path: Path) -> None:
    for line in path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def v3_system() -> str:
    tree = ast.parse(V3_DIALOGUE.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "_SYSTEM":
                    value = ast.literal_eval(node.value)
                    if not isinstance(value, str):
                        raise RuntimeError("v3 system is not text")
                    return value
    raise RuntimeError("v3 system not found")


def load_v3_product():
    spec = importlib.util.spec_from_file_location("ai_model_v3_product", V3_PRODUCT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def done_keys() -> set[tuple]:
    if not OUT.is_file():
        return set()
    keys = set()
    for line in OUT.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        keys.add((row["model"], row["effort"], row["prompt"], row["id"], row["repeat"]))
    return keys


def post(body: dict) -> dict:
    from app.config import settings

    key = (settings.openai_api_key or "").strip()
    req = Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=90) as res:
            return json.loads(res.read().decode("utf-8"))
    except HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {exc.code} {text[:180]}") from None


def prompt_tokens(system: str, user: str) -> tuple[int, int]:
    from app.ai.model_caps import chat_params

    body = {"model": "gpt-5-mini", "messages": [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]}
    body.update(chat_params("gpt-5-mini", effort="low", temperature=None, max_tokens=16))
    data = post(body)
    usage = data.get("usage") or {}
    details = usage.get("prompt_tokens_details") or {}
    return int(usage.get("prompt_tokens") or 0), int(details.get("cached_tokens") or 0)


def measure_parts(dialogue, screens, label: str) -> dict:
    from app.ai.dialogue import answer_land
    from app.ai.schemas import AiChatRequest
    from app.ai.sessions import get_or_create
    import app.ai.llm as llm

    captured: dict = {}
    real = llm._openai_chat

    def wrapped(**kwargs):
        captured.setdefault("system", kwargs.get("system", ""))
        captured.setdefault("user", kwargs.get("user", ""))
        kwargs["timeout"] = 120
        return real(**kwargs)

    llm._openai_chat = wrapped
    try:
        answer_land(AiChatRequest(message=QUESTIONS[0][2], context=screens["wide80"]), get_or_create(None))
    finally:
        llm._openai_chat = real
    user = json.loads(captured["user"])
    system = captured["system"]
    pack = user["product_knowledge"][0]
    cards = user["product_knowledge"][1:]
    pieces = {
        "system_only": prompt_tokens(system, " "),
        "plus_pack": prompt_tokens(system, json.dumps({"product_knowledge": [pack]}, ensure_ascii=False)),
        "plus_cards": prompt_tokens(system, json.dumps({"product_knowledge": user["product_knowledge"]}, ensure_ascii=False)),
        "plus_screen": prompt_tokens(system, json.dumps({
            "product_knowledge": user["product_knowledge"], "sources": user["sources"],
        }, ensure_ascii=False)),
        "full": prompt_tokens(system, captured["user"]),
    }
    full_again = prompt_tokens(system, captured["user"])
    names = ["system_only", "plus_pack", "plus_cards", "plus_screen", "full"]
    delta = {}
    previous = 0
    for name in names:
        delta[name] = pieces[name][0] - previous
        previous = pieces[name][0]
    return {
        "prompt": label,
        "chars": {
            "system": len(system),
            "knowledge_pack": len(pack),
            "domain_cards": len(json.dumps(cards, ensure_ascii=False)),
            "sources": len(json.dumps(user["sources"], ensure_ascii=False)),
            "conversation": len(json.dumps(user["conversation"], ensure_ascii=False)),
        },
        "prompt_tokens": {name: pieces[name][0] for name in names},
        "incremental_tokens": delta,
        "repeat_cached_tokens": full_again[1],
        "repeat_prompt_tokens": full_again[0],
        "note": "증분은 같은 시스템 위에 조각을 더해 gpt-5-mini로 센 입력 토큰 차이다. 질문 1의 실제 호출 1회가 앞에 있다.",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--skip-parts", action="store_true")
    args = parser.parse_args()
    os.environ["AI_MONTHLY_CALL_LIMIT"] = "0"
    os.environ["AI_MONTHLY_BUDGET_KRW"] = "0"
    os.environ["AI_SUBSCRIPTION_QUOTA_ENABLED"] = "false"
    os.environ["AI_USAGE_LOG_DIR"] = r"D:\tmp\ai-model-001-usage"
    load_env(ENV)
    print("key_present", bool(os.environ.get("OPENAI_API_KEY", "").strip()), flush=True)
    backend = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(backend))
    from app.ai.dialogue import answer_land
    from app.ai.schemas import AiChatRequest, AiContext
    from app.ai.sessions import get_or_create
    from app.config import settings
    import app.ai.dialogue as dialogue
    import app.ai.llm as llm

    built = {"region_label": "대전광역시 중구", "asset_type": "commercial,detached", "as_of_month": "2026-10"}
    land_scope = {"region_label": "대전광역시 중구", "region_level": "sigungu", "as_of_month": "2026-10"}
    screens = {
        "wide80": AiContext(app="built", panel="PredictionCard", purpose="prediction", scope=built,
                            facts={**PREDICTION, "interval_level": 0.80}),
        "wide95": AiContext(app="built", panel="PredictionCard", purpose="prediction", scope=built, facts={
            **PREDICTION, "interval_level": 0.95, "pi_lower": 18000.4, "pi_upper": 62000.6}),
        "land": AiContext(app="land", panel="LandMatrix", purpose="statistics", scope=land_scope, facts=LAND),
    }
    main_system = dialogue._SYSTEM
    main_pack = dialogue.product_knowledge_pack
    main_cards = dialogue.format_all_domain_cards
    system_v3 = v3_system()
    product_v3 = load_v3_product()

    def use(prompt: str) -> None:
        if prompt == "v3":
            dialogue._SYSTEM = system_v3
            dialogue.product_knowledge_pack = product_v3.product_knowledge_pack
            dialogue.format_all_domain_cards = product_v3.format_all_domain_cards
        else:
            dialogue._SYSTEM = main_system
            dialogue.product_knowledge_pack = main_pack
            dialogue.format_all_domain_cards = main_cards

    if not args.skip_parts and not args.smoke and not PARTS.is_file():
        parts = []
        for label in ("main", "v3"):
            use(label)
            settings.openai_model = "gpt-5-mini"
            settings.openai_model_macro_chat = ""
            settings.ai_reasoning_effort = "low"
            settings.ai_reasoning_effort_macro_chat = ""
            parts.append(measure_parts(dialogue, screens, label))
            print("parts", label, parts[-1]["incremental_tokens"], flush=True)
        PARTS.write_text(json.dumps(parts, ensure_ascii=False, indent=2), encoding="utf-8")

    finished = done_keys()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    found: dict = {}
    original_finish = dialogue.finish_question

    def wrapped_finish(question, response=None):
        found["validation"] = question.validation
        return original_finish(question, response)

    dialogue.finish_question = wrapped_finish
    real_chat = llm._openai_chat

    def wrapped_chat(**kwargs):
        kwargs["timeout"] = 120
        text = real_chat(**kwargs)
        found.setdefault("calls", []).append(dict(llm.last_call))
        return text

    llm._openai_chat = wrapped_chat
    combos = COMBOS[:1] if args.smoke else COMBOS
    questions = QUESTIONS[:1] if args.smoke else QUESTIONS
    for model, effort, prompt in combos:
        use(prompt)
        settings.openai_model = model
        settings.openai_model_macro_chat = ""
        settings.ai_reasoning_effort = effort
        settings.ai_reasoning_effort_macro_chat = ""
        for qid, screen, message, repeats in questions:
            for repeat in range(1, (1 if args.smoke else repeats) + 1):
                key = (model, effort, prompt, qid, repeat)
                if key in finished:
                    print("skip", key, flush=True)
                    continue
                found.clear()
                started = time.perf_counter()
                row = {
                    "model": model, "effort": effort, "prompt": prompt,
                    "id": qid, "repeat": repeat, "question": message,
                }
                try:
                    response = answer_land(AiChatRequest(message=message, context=screens[screen]), get_or_create(None))
                    calls = found.get("calls") or []
                    row.update({
                        "validation": found.get("validation", "none"),
                        "route": response.route,
                        "error_code": response.error_code,
                        "answer": response.answer,
                        "seconds": round(time.perf_counter() - started, 2),
                        "llm_calls": len(calls),
                        "served_model": (calls[-1].get("served_model") if calls else ""),
                        "prompt_tokens": sum(int(c.get("prompt_tokens") or 0) for c in calls),
                        "cached_tokens": sum(int(c.get("cached_tokens") or 0) for c in calls),
                        "completion_tokens": sum(int(c.get("completion_tokens") or 0) for c in calls),
                        "reasoning_tokens": sum(int(c.get("reasoning_tokens") or 0) for c in calls),
                    })
                except Exception as exc:
                    row.update({
                        "validation": "error", "route": "", "error_code": type(exc).__name__,
                        "answer": traceback.format_exc().splitlines()[-1][:300],
                        "seconds": round(time.perf_counter() - started, 2),
                        "llm_calls": 0, "served_model": "",
                        "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0,
                    })
                    print("ERR", exc, flush=True)
                with OUT.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                print(f"{model} {effort} {prompt} {qid}-{repeat} {row['validation']} {row['seconds']}s", flush=True)
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
