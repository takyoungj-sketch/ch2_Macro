# AI-CTX-002 RESULT

기준: v1 + 보충 v1. 개선창 2. push, merge, 배포는 하지 않았다.

구현 커밋: `d5ed1ab17c3b0d07f66f0b170322c2f8d23240a1`
브랜치: `cursor/ai-ctx-002-pred-evidence` (origin/main `96491188`에서 분기, 원격 push 없음)
이 문서는 그 다음 커밋에 있다.

## S1 원인

운영에서 2026-12-02 11:49, 같은 예측 화면, 질문 「지금 범위 수준이 몇 %야?」에 답이 「현재 표시된 예측범위의 수준 정보는 확인할 수 없어요.」였다.

1. 배포 기록의 Macro 코드는 `ca5fd77da7a42c44e6c1faf1c6bf2d9ee7bfd615`이다. DEPLOY-1201B는 scope `all`로 frontend-built를 빌드하고 백엔드를 재시작했다. `ca5fd77d`와 origin/main `96491188` 사이에서 `backend/app/ai/dialogue.py`, `backend/app/ai/prediction_narrative.py`, `frontend-built/` 전체의 diff는 비어 있다. 배포된 소스의 `aiContext.ts`는 `predict.interval_level`을 복사하고, `dialogue.py`는 0.70/0.80/0.95를 「범위 수준 N%」로 등록한다. 공개 `https://macro.ch2data.com/built/index.html`은 HTTP 401이다. SSH와 설정 변경은 하지 않았다. 서버에 올라가 있는 frontend-built 번들 해시는 T 확인 필요.
2. 로컬 재현은 대소읍 상업업무 PredictionCard 합성 요청이다. `interval_level` 0.8. 운영 모델 gpt-6.1-terra, effort low, `answer_land`. 근거와 프롬프트에는 「범위 수준 80%」가 들어 있었다. origin/main 비교의 S1 원문은 「현재 표시된 예측범위의 수준 정보를 확인할 수 없어요.」이고, 질문 2도 「표시된 범위의 수준 정보는 확인할 수 없습니다.」였다. 문장 수정 전 브랜치 S1도 「현재 표시된 범위의 수준 정보를 확인할 수 없어요.」였다. 그 JSON은 `D:\ch2\_agent_tmp\cursor-ai\compare-branch-before-s1-sentence.json`이다. `number_policy`는 그 문장을 지우지 않았다. validation은 pass, 호출은 1회였다. 짧은 facts로 먼저 호출한 terra 1회는 「지금 예측범위 수준은 80%입니다.」라서, 거절은 매 호출에 나오지는 않는다. 운영과 같은 문장은 증거가 있는 요청에서도 재현됐다.
3. 원인은 `backend/app/ai/knowledge/product.py`의 `PREDICTION_INTERVAL_LEVEL` 첫 문장이다. 모델에게 원본 키 `interval_level`을 읽고, 그 필드가 비어 있으면 수준을 확인할 수 없다고 말하게 했다. 채팅 근거에 들어가는 라벨은 「범위 수준」이고 원본 키는 프롬프트의 사실 목록에 없다. 지식 문장 안에 `interval_level`이라는 단어가 있어, 수정 전 프로브의 `prompt_has_raw_field`는 true였다. 첫 문장만 근거 라벨을 가리키도록 바꿨다. 수정 후 같은 합성 요청의 terra 1회는 validation pass, `prompt_has_level_fact` true, `prompt_has_raw_field` false, 답 「지금 범위 수준은 80%입니다.」였다. 기록된 branch 비교의 S1도 「지금 범위 수준은 80%입니다.」이다. 꼬리 문장과 시스템 프롬프트는 그대로다. 프론트는 수정하지 않았다.

## 변경 파일

- `backend/app/ai/dialogue.py`
- `backend/app/ai/knowledge/product.py`
- `backend/tests/test_ai_ctx_002_prediction_evidence.py`
- `backend/tests/manual/compare_free_answer.py` (pytest 수집 대상 아님)
- `tasks/AI-CTX-002/COMPARE.md`
- `tasks/AI-CTX-002/RESULT.md` (이 문서)

`git diff --stat origin/main`의 구현 커밋에는 `frontend/`, `shared/`, `backend/app/built/`가 없다. 숨김 조건은 origin/main의 PredictPanel, BasicPredictionResult와 서버 `should_suppress_y_hat`을 읽어서 맞춘 것이다. 그 파일들은 편집하지 않았다.

시작 시 `CH2_SHARED_OPS`의 `python scripts\ingest_opus.py`는 종료 코드 2였다. 사유는 push 거부와 이 작업과 무관한 미커밋 파일이다. 그 파일은 건드리지 않았다. 작업 트리는 더러운 `D:\ch2\ch2_Macro`가 아니라 origin/main에서 만든 `D:\ch2\ch2_Macro-cursor-ai-ctx-002`이다. IMP-UI-001 브랜치와 워킹트리는 쓰지 않았다.

## 노출 조건

복합 예측(`unit == "만원"`)만 아래 규칙을 탄다. 토지 지역회귀의 만원/㎡는 금액 반올림, 숨김, C2 필드를 타지 않는다.

| 요청 | 추정금액·PI·CI | 함께 남는 문장 |
| --- | --- | --- |
| `y_hat_suppressed`가 true | 숫자 다섯 개를 등록하지 않음 | `화면 표시: 추정금액 숨김, 사유: 외삽 수준 N`. 수준이 정수가 아니면 사유 없이 `화면 표시: 추정금액 숨김` |
| 외삽 수준이 4 이상이고 `response_scale`이 `log` | 위와 같음 | 위와 같음 |
| 외삽 수준이 4 이상이어도 척도가 `linear` | 다섯 금액을 등록 | 화면과 같이 금액을 남긴다 |
| 숨김이 아니고 추정값이 0 이하 | 반올림한 금액을 등록 | 기존 B-01 문장. 「추정금액·가격으로 단정해 말하지 말고」를 유지한다 |
| 숨김이 아니고 하한만 음수 | 음수 하한을 포함한 금액을 등록 | 기존 「구간 하한이 0 미만이다. …」 |
| 그 외 | 다섯 금액을 `screen_round_manwon`으로 등록 |  |

`nonpositive_estimate`와 `negative_lower_bound`만으로는 금액을 빼지 않는다. 화면이 숫자와 안내를 함께 보여주는 경우다. 범위 수준 70/80/95는 숨김과 별도로, 값이 0.70/0.80/0.95일 때만 등록한다. 0.5처럼 모르는 값은 수준을 만들지 않는다.

## 지식 해시

SHA-256, `product_knowledge_pack`, 기본 feature scope. 시스템 프롬프트는 해시 밖이다.

| app | panel | 이전 | 이후 |
| --- | --- | --- | --- |
| built | (빈 패널) | `bf08345f88913e4a00e7290c0fe14584be7e24692b6056fd910377eb04a24767` | 같음 |
| built | RegressionCard | `da403d660a1329beca6a69b935358210f0c99dec8f678d3e828896c70bb0f5f6` | `a32872d4fd413d95e401f0fe47e162b1668aabca533d5164f11fed19448339df` |
| built | RegressionScatterCard | `da403d660a1329beca6a69b935358210f0c99dec8f678d3e828896c70bb0f5f6` | 같음 |
| built | RecommendationCard | `5370a14864e79e3508bdd5a80f7567effd2401dd4b8eec39dbff069d3206bde0` | `4766b5dd60037dfa5d74fdb05bb7a21a31e8cd8dc77371166a84abd3ad25f43d` |
| built | ModelSelectionCard | `5370a14864e79e3508bdd5a80f7567effd2401dd4b8eec39dbff069d3206bde0` | `4766b5dd60037dfa5d74fdb05bb7a21a31e8cd8dc77371166a84abd3ad25f43d` |
| built | PredictionCard | `8ac8f9d2311d1ce61f7c02eecbc685a0b0f3e9b429a3d598408bcb909759523c` | `adb5fd9d0c6c8a8d320e76525993e2574e8de3d0aba77ee29d67ec0f2de7b3d8` |
| land | LandMatrix | `ec1643be14b2b1ed5dc42d00b904cb3028ab83f97c59a2702312b7ccb36ffb2f` | 같음 |
| collective | BuildingRegressionPanel | `a2c7dafb00ebf0f969fe16c96f1b97cb3e73add15f9adcb36935110cec73ae9a` | 같음 |
| rent | RentListCard | `8cba5da82eae8e658ab67a031795051dac88b353e9f1e54c2fa541c87f2abe73` | 같음 |
| profile | RegionalProfile | `6efbd967ad2a25792887c4e0c59d0b27a5d93438c7067b6a2f053c4f958cafe7` | 같음 |
| insight | InsightReport | `8d6d00d5ae733fa711189b601a263cefc5f7e6d02f8f333c5e1e5655e7ab78fa` | 같음 |

바뀐 패널은 RegressionCard, RecommendationCard, ModelSelectionCard, PredictionCard이다. PredictionCard만 지표 정의와 범위 수준 첫 문장이 함께 바뀌었다. 나머지 세 패널은 지표 정의만 붙었다. 산점도, 빈 패널, 토지, 집합, 임대, 프로필, 인사이트는 이전 해시 그대로다.

## 테스트

- `test_ai_ctx_002_prediction_evidence.py`, `test_built_interval_narrative.py`, `test_built_p1_audit_fixes.py`, `test_ai_gateway.py`, `test_ai_planner.py`, `test_land_ai_dialogue.py`: 206 passed, 5 skipped.
- `tests`에서 `test_profile_national_rank.py`만 제외: 1701 passed, 16 failed, 65 skipped.
- `test_profile_national_rank.py` 단독: 12 passed.
- 16건은 이 변경 밖이다. origin/main 작업트리에서 `test_insight_11.py::test_insight_11_bundle_not_01`과 `test_api_param_warn.py::test_real_route_counts_commercial_date_params`를 다시 실행했고 둘 다 실패했다. 인사이트 가이드 번호, 지역 전체 자산, 집합건물 키, 세종 주소, 필드노트 권한, 수익률 PDF 경로는 이 커밋의 파일이 아니다.
- 새 테스트: 숨김이면 금액·구간 사실이 0이고 숨김 문장이 있다. 수준 4와 log는 플래그 없이도 숨긴다. 수준 4와 linear는 금액을 남긴다. 0 이하 추정과 음수 하한은 금액을 남기고 기존 문장을 유지한다. C2 필드는 화면 정밀도로 등록되고 `number_policy`를 통과한다. 0.70/0.80/0.95만 70/80/95가 되고 0.5는 수준을 만들지 않는다. 지표 정의는 위 네 패널에만 있다.

## 비교

원문: `tasks/AI-CTX-002/COMPARE.md`

기록된 비교는 main 6회, 문장 수정 후 branch 7회, 합 13회다. 모델은 gpt-6.1-terra, effort low. main은 6문항 모두 validation pass. branch는 질문 1만 repaired(2회), 나머지와 S1은 pass(각 1회).

표 밖의 terra 호출: 문장 수정 전 branch 전체 7회, 수정 전 짧은 컨텍스트 1회, 수정 후 단건 1회. terra 합계 22회. `.env` fallback인 gpt-5-mini 2회는 운영 모델이 아니다. 비교 상한 25회 안에서 멈췄다.

## 배포 제안

Macro 백엔드만. DB 변경 없음. 시점은 총괄이 정한다. IMP-UI-001과 파일이 겹치지 않는다. 이 창에서 push, merge, 배포는 하지 않았다. 리뷰어는 Codex이고, 리뷰 지시문은 이 문서에 쓰지 않는다.

## 남은 위험

- 서버에 있는 frontend-built 번들 해시는 401이라 확인하지 못했다. T 확인 필요.
- 예측 카드의 계수, R², MAPE 수치, 잔차는 여전히 요청에 없다. 정의 문장만 지식에 붙었다. 수치를 화면에 실어 보내는 일은 PredictPanel 쪽이고 AI-CTX-003, IMP-UI-001과 겹칠 수 있다.
- `PREDICTION_INTERVAL_LEVEL`의 뒤쪽 문장은 기존 그대로다. 「로그 모형도 함께 확인하라고 말한다」, 「먼저 말하고」가 남아 있다. 이번 라운드에서 그 문장은 고치지 않았다.
- 금액이 화면에 보이는 0 이하 추정에는 기존 B-01 문장 「단정해 말하지 말고」가 그대로 붙는다.
- 전체 `pytest tests`를 한 번에 돌리면 `test_profile_national_rank.py` 수집이 기존 `db_utils` 경로 그림자 때문에 깨질 수 있다. 이번 실행은 그 파일을 분리했다.
- 로컬 `.env`의 기본 채팅 모델은 terra가 아니다. 비교 스크립트가 호출 전에 `OPENAI_MODEL_MACRO_CHAT=gpt-6.1-terra`, `AI_REASONING_EFFORT_MACRO_CHAT=low`를 넣었다.
- 브라우저로 대소읍 화면을 열지는 않았다. 재현은 `aiContext`가 보내는 합성 PredictionCard다.

## 이번 라운드에 넣은 문장 전문

근거 노트:

- `화면 표시: 추정금액 숨김, 사유: 외삽 수준 {정수}`
- `화면 표시: 추정금액 숨김`
- `반응 척도: 선형`
- `반응 척도: 로그`
- `반응 척도: 로그-로그`
- `서버 경고: {warnings 항목}`
- `외삽 수준: {정수}`

숫자 라벨: `조정 R²`(소수 3자리), `{라벨} 입력값`, `{라벨} 학습 범위 하한`, `{라벨} 학습 범위 상한`, `{라벨} 외삽 수준`, `Duan 보정계수`(소수 3자리), `가격 기준 연도`(단위 년). 연속 변수 단위는 연면적·대지면적 ㎡, 경과연수 년, 도로너비 m, 공시지가 원/㎡. 학습 최소·최대는 `screen_round_manwon`.

지식 `CH2_VALIDATION_METRICS`:

```
CH2 검증 지표:
- 학습 MAPE는 적합에 쓴 거래의 원척도 절대백분율오차 평균이다. 실제 금액이나 예측이 유한하지 않거나 실제 금액이 0인 거래는 평균에서 빠진다. 로그·로그-로그는 역변환한 금액에 그 적합의 Duan 보정을 곱한 예측으로 계산한다.
- 탐색 CV-MAPE는 화면 표기 탐색 CV-MAPE, CV-MAPE, 탐색 CS-MAPE와 같은 지표다. 후보 비교에 쓰는 과거 연도 학습·다음 연도 평가의 롤링 검증이다. 마지막 연도 확인이 켜져 있고 계약연도가 3개 이상이면 마지막 연도는 탐색에서 빠진다. 연도가 3개 미만이면 확인 값은 없고 탐색은 그 롤링을 그대로 쓴다. 연도가 2개 미만이거나 계약연도가 없으면 두 값 모두 없다. 지표는 거래별 절대오차율을 모아 평균한 값이며 연도별 MAPE의 단순평균이 아니다. 로그 계열은 각 폴드의 학습 잔차로만 Duan 보정을 한다. 평가 해의 거래 중 예측이 유한하지 않거나 실제 금액이 0인 거래가 있으면 그 해는 평균에 들어가지 않는다.
- 확인 CV-MAPE는 같은 롤링 계산의 마지막 연도 단일 홀드아웃이다. 그보다 이른 연도로 학습하고 마지막 연도 거래만 평가한다. 연도나 표본이 부족하거나 적합·예측이 실패하면 값이 없다. Twin은 채점만 같은 내 지역 거래로 제한하는 마스크를 쓸 수 있고, 학습은 그 연도보다 앞선 행 전체다.
```

범위 수준 첫 문장. 이 문장만 바꿨다.

```
예측 화면의 범위 수준은 근거 항목 '범위 수준 N%'에 있다. N은 70·80·95 중 하나다. 그 항목이 없으면 수준 숫자는 근거에 없다. 범위의 금액은 근거에 있는 값이다. 없는 값을 95로 채우지 않는다
```

## 명령형 자체 점검

위 근거 노트, 숫자 라벨, `CH2_VALIDATION_METRICS`, 범위 수준 첫 문장을 확인했다. 「이렇게 답하라」, 「먼저」, 「제시하라」, 「안내하라」, 「말하라」는 없다.

「없는 값을 95로 채우지 않는다」는 기존 테스트가 잠가 둔 문장이고, 빈 수준을 95로 만들지 않는다는 사실이다. 답변 순서를 정하지 않는다.

같은 상수의 뒤쪽 문장과, 화면에 금액이 보일 때의 B-01 「단정해 말하지 말고」는 이번 라운드에서 추가한 문장이 아니다. 그대로 남아 있다.
