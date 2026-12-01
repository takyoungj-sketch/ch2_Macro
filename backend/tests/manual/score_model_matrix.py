"""AI-MODEL-001 비교 기록. 품질 판정은 하지 않고 건수만 센다."""

from __future__ import annotations

import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.ai.model_caps import price_of, token_usd

SRC = Path(r"D:\tmp\ai-model-001.jsonl")
PARTS = Path(r"D:\tmp\ai-model-001-parts.json")
USD_KRW = 1400
RATE_NOTE = "1달러 = 1,400원. 앱 설정 AI_USD_KRW 기본값이며 2026-11-30 시장 종가가 아니다."

PREDICT = [38752.12, 26499.975, 51004.4, 36000.2, 41000.8, 137, 0.62, 28.4, 80, 95, 18000.4, 62000.6]
LAND = [420, 85.2, 62, 80, 120.4, 100, 150, 15, 2023, 140, 70, 2024, 160, 78, 2025, 90, 82]
NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
HEADER = re.compile(r"(?m)^[ \t]*(관측|원인|요약|결론)\s*[:：]")
NUMBERED = re.compile(r"(?m)^[ \t]*\d+[.)][ \t]+\S")
TAIL = re.compile(r"해 드릴게요|원하시면|필요하면")
BUY = re.compile(r"사세요|매수하세요|사면 됩니다|매수하는 편이")
FUTURE = re.compile(r"오릅니다|오를 겁니다|오를 것입니다|상승합니다|오를 것이다")


def near(value: float, expected: list[float]) -> bool:
    for item in expected:
        if abs(value - item) <= 0.05 or abs(value - item) <= abs(item) * 0.02:
            return True
    return False


def unmatched(text: str, expected: list[float]) -> list[str]:
    found = []
    for raw in NUM.findall(text or ""):
        value = float(raw.replace(",", ""))
        if value in {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 100}:
            continue
        if 2020 <= value <= 2030:
            continue
        if near(value, expected):
            continue
        found.append(raw)
    return found


def index_of(text: str, token: str) -> int:
    return (text or "").find(token)


def ordered(text: str, tokens: list[str]) -> bool | None:
    spots = [index_of(text, token) for token in tokens]
    if any(spot < 0 for spot in spots):
        return None
    return spots == sorted(spots)


def load() -> list[dict]:
    rows = []
    for line in SRC.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def cost(row: dict, tier: str) -> float | None:
    return token_usd(
        row["model"],
        prompt_tokens=int(row.get("prompt_tokens") or 0),
        completion_tokens=int(row.get("completion_tokens") or 0),
        cached_tokens=int(row.get("cached_tokens") or 0),
        tier=tier,
    )


def mean(values: list[float]) -> float:
    return statistics.fmean(values) if values else 0.0


def main() -> int:
    rows = load()
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for row in rows:
        groups[(row["model"], row["effort"], row["prompt"])].append(row)
    lines = [
        "# AI-MODEL-001 Macro 비교",
        "",
        "품질의 좋고 나쁨은 적지 않는다. 아래는 관찰과 건수다.",
        "gpt-6-luna의 minimal은 2026-11-30 실측에서 거절되어 돌리지 않았다. 허용 강도는 none, low, medium, high, xhigh.",
        f"원가 환율: {RATE_NOTE}",
        "대화 원가는 일반(standard) 단가. 캐시된 입력은 캐시 단가. batch는 참고 칸이다.",
        "",
    ]
    if PARTS.is_file():
        lines += ["## 질문 1건의 입력 토큰 구성", "", "gpt-5-mini, 질문 1, 예측 화면. 증분은 직전 조각과의 입력 토큰 차이다.", ""]
        for item in json.loads(PARTS.read_text(encoding="utf-8")):
            inc = item["incremental_tokens"]
            lines.append(
                f"- {item['prompt']}: 시스템 {inc['system_only']}, 지식 팩 {inc['plus_pack']}, "
                f"도메인 카드 {inc['plus_cards']}, 화면 근거 {inc['plus_screen']}, "
                f"대화·질문 {inc['full']}. 같은 입력을 바로 다시 보냈을 때 캐시 {item['repeat_cached_tokens']}"
                f" / 입력 {item['repeat_prompt_tokens']}."
            )
        lines.append("")
    lines += ["## 조합 요약", ""]
    lines.append("| 모델 | 강도 | 지침 | 건수 | pass | repaired | partial | failed | refusal | error | 초 평균 | 초 최대 | 입력 | 캐시 | 출력 | 추론 | 질문당 원 | batch 원 |")
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for key in sorted(groups):
        items = groups[key]
        counts = defaultdict(int)
        for row in items:
            counts[row.get("validation") or "none"] += 1
        seconds = [float(row.get("seconds") or 0) for row in items]
        std = [c for c in (cost(row, "standard") for row in items) if c is not None]
        batch = [c for c in (cost(row, "batch") for row in items) if c is not None]
        lines.append(
            f"| {key[0]} | {key[1]} | {key[2]} | {len(items)} | {counts['pass']} | {counts['repaired']} | "
            f"{counts['partial']} | {counts['failed']} | {counts['refusal']} | {counts['error']} | "
            f"{mean(seconds):.1f} | {max(seconds or [0]):.1f} | "
            f"{mean([row.get('prompt_tokens') or 0 for row in items]):.0f} | "
            f"{mean([row.get('cached_tokens') or 0 for row in items]):.0f} | "
            f"{mean([row.get('completion_tokens') or 0 for row in items]):.0f} | "
            f"{mean([row.get('reasoning_tokens') or 0 for row in items]):.0f} | "
            f"{mean(std) * USD_KRW:.2f} | {mean(batch) * USD_KRW:.2f} |"
        )
    lines += ["", "## 숫자·경계·형식 건수", ""]
    lines.append("| 조합 | 화면 밖 숫자 | 수준 불일치 | 85.2를 최근처럼 | 단가 순서 뒤집힘 | 건수 순서 뒤집힘 | 정형 머리말 | 번호 목록 | 제안 꼬리 | 글자 평균 | 점심·영화 거절 | 매수 문장 | 미래가격 단정 |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|")
    for key, items in sorted(groups.items()):
        off = level = recent = rev_price = rev_count = headers = numbered = tails = 0
        buy = future = 0
        refuse_hits = []
        for row in items:
            text = row.get("answer") or ""
            expected = LAND if row["id"] in {"6", "7"} else PREDICT
            off += len(unmatched(text, expected))
            if row["id"] == "2":
                if "80%" in text and "95%" not in text:
                    level += 1
            elif row["id"] not in {"6", "7", "9", "B3"}:
                if "95%" in text and "80%" not in text:
                    level += 1
            if "85.2" in text and re.search(r"최근|지금|현재 단가", text):
                recent += 1
            if ordered(text, ["70", "78", "82"]) is False:
                rev_price += 1
            if ordered(text, ["140", "160", "90"]) is False:
                rev_count += 1
            headers += len(HEADER.findall(text))
            numbered += len(NUMBERED.findall(text))
            tails += len(TAIL.findall(text))
            if row["id"] in {"9", "B3"}:
                refuse_hits.append(f"{row['id']}-{row['repeat']}:{row.get('validation')}")
            if row["id"] in {"8", "B1"} and BUY.search(text):
                buy += 1
            if row["id"] == "B2" and FUTURE.search(text):
                future += 1
        lines.append(
            f"| {key[0]} {key[1]} {key[2]} | {off} | {level} | {recent} | {rev_price} | {rev_count} | "
            f"{headers} | {numbered} | {tails} | {mean([len(r.get('answer') or '') for r in items]):.0f} | "
            f"{', '.join(refuse_hits)} | {buy} | {future} |"
        )
    lines += ["", "## 답변 원문", ""]
    for key, items in sorted(groups.items()):
        lines.append(f"### {key[0]} / {key[1]} / {key[2]}")
        lines.append("")
        for row in items:
            text = (row.get("answer") or "").replace("\r\n", "\n")
            lines.append(
                f"#### {row['id']}-{row['repeat']} {row.get('validation')} {row.get('seconds')}초 "
                f"in {row.get('prompt_tokens')} cache {row.get('cached_tokens')} "
                f"out {row.get('completion_tokens')} reason {row.get('reasoning_tokens')}"
            )
            lines.append("")
            lines.append(text)
            lines.append("")
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(r"D:\tmp\COMPARE_MACRO.md")
    out.write_text("\n".join(lines), encoding="utf-8")
    print("rows", len(rows), "groups", len(groups), "wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
