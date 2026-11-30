# AI-MODEL-001 결과

기준: 조사·비교지시서 v2. 착수는 v2만 했다. v1은 시작하지 않았다.
브랜치 `cursor/ai-model-001`, worktree `D:\ch2\ch2_Macro-cursor-ai-model-001`, 시작점 `991bb687`.
코드 커밋 `bc12c1d`. 푸시하지 않았다. 운영 `.env`, 서버, 배포, `config.py`의 기본 모델은 바꾸지 않았다.
비교 원문: `COMPARE_MACRO.md`, `COMPARE_FIELDNOTE.md`. 품질 판정은 적지 않았다.

## A. 현재 모델

개발 `.env`(`D:\ch2\ch2_Macro\backend\.env`)에는 `OPENAI_MODEL=gpt-5-mini`만 있다. `AI_REASONING_EFFORT`는 없다. 코드 기본은 `low`다.
AI-NEG 비교 장부 `D:\tmp\ai-neg-usage\2026-11.jsonl`(2026-11-30, 개발 키)의 `served_model`은 `gpt-5-mini-2025-08-07`이다. 운영 호출이 아니다.

FieldNote 사진 분석은 같은 `OPENAI_MODEL`을 쓴다. `fieldnote_ai_prompts._model()`이 `settings.openai_model`을 읽었고, 라우터는 추론 강도를 `low`로 고정해 보냈다. 별도 변수는 없었다.

개발 키로 `GET /v1/models`(2026-11-30)에 후보가 모두 있었다. `gpt-6.2-sol`이 있어 `gpt-6.1-sol`은 비교에서 빼 두었다. `gpt-6-luna`의 `minimal`은 같은 날 호출에서 거절됐다. 허용값은 `none`, `low`, `medium`, `high`, `xhigh`다. minimal 비교는 하지 않았다.

## B. 환경변수로 모델을 바꾸는 구조

`config.py` 기본 모델은 `gpt-5-mini` 그대로다. 추가한 값은 비어 있고, 비어 있으면 기존 `OPENAI_MODEL`과 `AI_REASONING_EFFORT`를 쓴다.

| 용도 | 모델 | 추론 강도 |
|---|---|---|
| Macro 대화 | `OPENAI_MODEL_MACRO_CHAT` | `AI_REASONING_EFFORT_MACRO_CHAT` |
| Macro explain 합성 | `OPENAI_MODEL_MACRO_EXPLAIN` | `AI_REASONING_EFFORT_MACRO_EXPLAIN` |
| FieldNote 이미지 | `OPENAI_MODEL_FIELDNOTE_VISION` | `AI_REASONING_EFFORT_FIELDNOTE_VISION` |

능력표는 `backend/app/ai/model_caps.py`다. 접두어가 긴 항목이 이긴다. 표에 없는 강도, temperature, `max_tokens`는 보내지 않는다. 없는 모델은 `AI_MODEL_CAPS_OVERRIDE` JSON으로 접두어를 추가한다.

2026-11-30 Chat Completions 실측:

| 접두어 | 토큰 파라미터 | 받는 강도 | temperature | 이미지 |
|---|---|---|---|---|
| gpt-5 | `max_completion_tokens` | minimal, low, medium, high | 안 보냄 | 받음 |
| gpt-6-luna, gpt-6.1-terra | `max_completion_tokens` | none, low, medium, high, xhigh | effort가 none일 때만 | 받음 |
| gpt-6.2-sol, gpt-6.2-astra | `max_completion_tokens` | low, medium, high, xhigh | 안 보냄 | 받음 |

모델 문서에 terra의 `max`가 있으나, 같은 날 API는 `max`를 거절했다. 표는 API가 알려 준 목록을 따른다. `max_tokens`는 다섯 후보 모두 거절했다.

단가는 같은 날 [공식 가격표](https://developers.openai.com/api/docs/pricing)의 short context(272K 이하)다. 대화 원가는 standard이고, 캐시된 입력은 캐시 단가다. batch·flex는 참고 단가다. `gpt-6.2-sol`과 `gpt-6.2-astra`는 가격표의 flex 목록에 없다. `AI_MODEL_PRICES_OVERRIDE` JSON으로 접두어별 standard/batch/flex를 덮어쓴다. 표에 없는 모델은 제공 기록에서 원가를 비우고 `cost_unknown`으로 남긴다. 월 예산 추정만 예전처럼 `gpt-5-mini` 단가로 대체한다.

표준 단가, USD / 1M 토큰, 입력 / 캐시 입력 / 출력:

| 모델 | standard | batch |
|---|---|---|
| gpt-5-mini | 0.25 / 0.025 / 2.00 | 0.125 / 0.0125 / 1.00 |
| gpt-6-luna | 0.10 / 0.01 / 0.50 | 0.05 / 0.005 / 0.25 |
| gpt-6.1-terra | 1.00 / 0.05 / 5.00 | 0.50 / 0.025 / 2.50 |
| gpt-6.2-sol | 2.00 / 0.10 / 10.00 | 1.00 / 0.05 / 5.00 |
| gpt-6.2-astra | 8.00 / 0.40 / 40.00 | 4.00 / 0.20 / 20.00 |

관련 시험 39건은 통과했다. 이 커밋이 Codex 검수 대상이다. 검수 요청은 하지 않았다.

비교가 빈 수준 칸을 모델 착오로 세지 않게, 이미 main 위에서 만든 수준 표시 수정 `e9e2158c`를 이 브랜치에 올려 두었다. 지침과 지식 문장은 이 브랜치에서 고치지 않았다. v3 지침은 비교 프로세스 안에서만 덮어썼다.

## C, D

Macro 10조합 × 28호출 = 280건. 실패 0. FieldNote 6조합 × 9장 = 54건. JSON 파싱과 이름 필드는 54/54. 상세는 두 비교 파일에 있다.

## E. 원가와 구독료

환율은 1달러 = 1,400원이다. 앱 설정 `AI_USD_KRW` 기본값이고, 2026-11-30 시장 종가가 아니다. 결제 수수료와 부가세는 모른다.

질문 1건(예측 화면, gpt-5-mini로 센 입력 토큰)의 구성. 바로 같은 입력을 다시 보냈을 때의 캐시다.

| 지침 | 시스템 | 지식 팩 | 도메인 카드 | 화면 | 대화·질문 | 합계 | 재전송 캐시 |
|---|---:|---:|---:|---:|---:|---:|---:|
| main | 1789 | 5382 | 1817 | 276 | 44 | 9308 | 9216 / 9308 |
| v3 | 2227 | 5343 | 1817 | 276 | 44 | 9707 | 9600 / 9707 |

시스템, 지식 팩, 도메인 카드가 입력의 약 97%다. 카드는 질문과 상관없이 매번 붙는다. 같은 앞부분을 바로 다시 보내면 입력의 약 99%가 캐시로 잡혔다. 캐시가 없는 첫 호출은 아래 표의 "캐시 없음" 열이다.

질문당 원은 초안과 재작성을 합친 실측이다. v3 지침, low. 캐시 없음은 같은 토큰을 캐시 단가 없이 다시 계산한 값이다.

| 모델 | 실측 원 | 캐시 없을 때 원 | 월 30 | 월 100 | 월 300 | 월 300 / 1만 원 |
|---|---:|---:|---:|---:|---:|---:|
| gpt-5-mini | 3.09 | 6.70 | 93 | 309 | 927 | 9% |
| gpt-6-luna | 1.23 | 2.08 | 37 | 123 | 369 | 4% |
| gpt-6.1-terra | 6.73 | 14.40 | 202 | 673 | 2,019 | 20% |
| gpt-6.1-terra medium | 7.33 | 15.00 | 220 | 733 | 2,199 | 22% |
| gpt-6.2-sol | 14.05 | 29.61 | 422 | 1,405 | 4,215 | 42% |
| gpt-6.2-sol medium | 15.32 | 31.09 | 460 | 1,532 | 4,596 | 46% |
| gpt-6.2-astra | 55.13 | 116.50 | 1,654 | 5,513 | 16,539 | 165% |

FieldNote 장당 원. 이번 9장은 캐시가 0이었다.

| 모델 | 장당 원 | 월 30 | 월 100 | 월 300 | 월 300 / 1만 원 |
|---|---:|---:|---:|---:|---:|
| gpt-5-mini low | 1.35 | 40 | 135 | 404 | 4% |
| gpt-6-luna low | 0.13 | 4 | 13 | 38 | 0.4% |
| gpt-6.1-terra low | 0.89 | 27 | 89 | 268 | 3% |
| gpt-6.1-terra medium | 1.21 | 36 | 121 | 362 | 4% |
| gpt-6.2-sol low | 1.95 | 58 | 195 | 585 | 6% |
| gpt-6.2-sol medium | 2.22 | 67 | 222 | 666 | 7% |

한 사람이 Macro 300건과 사진 300장을 같은 모델로 쓰면, 실측 기준으로 luna 약 407원, gpt-5-mini 약 1,331원, terra low 약 2,287원, sol low 약 4,800원이다. astra는 Macro 300건만 1만 원을 넘는다. 캐시가 없으면 대략 두 배다.

한도 장치는 두 층이다.

서버 전체 `AI_MONTHLY_CALL_LIMIT` 기본 200, `AI_MONTHLY_BUDGET_KRW` 기본 10,000원. 0이면 그 항목은 끄진다. 한도에 닿으면 그 달의 Macro 호출이 멈춘다. 이 한도는 한 사람이 아니라 서버 합계다.
`AI_SUBSCRIPTION_QUOTA_ENABLED` 기본은 꺼져 있다. 켜지면 개인 횟수 한도가 돈다. bundle은 Macro 질문 250, 사진 500, 문구 100, 주소표 100이다. trial Macro는 60이다. 개인 원가 상한 설정은 없다.
FieldNote 사진 월 한도는 유료 500, 체험 125, 관리자 1000이다. 구 단문/장문/주소표 한도와 하루 300회·5달러 상한, 계정·IP 속도 제한도 따로 있다.

## 총괄 확인

운영 서버의 `OPENAI_MODEL`, `AI_REASONING_EFFORT`, FieldNote 모델은 읽지 않았다. 개발 값은 위 A와 같다.
운영 모델을 바꾸거나 배포하는 일은 하지 않았다. T 승인 전이다.
