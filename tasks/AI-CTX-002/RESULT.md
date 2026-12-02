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

## 보완 v1

기준: 보완 v1. 이 절은 보완 커밋에 함께 있다. push, merge, 배포는 하지 않았다.

`PREDICTION_INTERVAL_LEVEL`만 바꿨다. 66행은 사실 문장으로 고치고, 67행은 삭제했다. 64·65행에 같은 사실(설명되지 않는 변동, 수준을 낮춰도 정확도가 오르지 않음)이 있다.

바꾸기 전:

```
- 선형 모형(response_scale이 linear)은 금액이 높은 물건에서 예측범위가 실제 가격 변동성을 충분히 반영하지 못할 수 있습니다. 로그 모형도 함께 확인하라고 말한다. log·loglog에는 이 문장을 붙이지 않는다. 일부 사례를 모든 선형 모형의 성질로 단정하지 않는다
- 폭이 넓다는 말에는 설명되지 않는 가격 변동을 먼저 말하고, 그다음 수준을 낮추는 것이 정확도를 올리지 않는다고 설명한다
```

바꾼 뒤:

```
- 금액이 높은 물건에서 예측범위가 실제 가격 변동성을 충분히 반영하지 못할 수 있습니다. 이 한계는 근거 항목 '반응 척도: 선형'일 때 해당하고, 로그·로그-로그에는 해당하지 않습니다. 같은 자료의 로그 모형 결과와 비교하면 이 차이를 볼 수 있다. 일부 사례를 모든 선형 모형의 성질로 일반화할 수 없다
```

상수 안에 `interval_level`, `response_scale`, 「말한다」, 「먼저」, 「그다음」, 「붙이지 않는다」는 없다. 시험 `test_prediction_interval_level_has_no_raw_keys_or_answer_orders`가 이것을 잠근다. 기존 시험이 잠근 「충분히 반영하지 못할 수 있습니다」는 사실 문장에 그대로 두었다. 서사 시험의 문장은 `prediction_narrative.py`에 있어 이 상수와 따로다.

같은 범위의 백엔드 시험: 207 passed, 5 skipped.

지식 해시. `PREDICTION_INTERVAL_LEVEL`을 붙이는 곳은 `product_knowledge_pack`의 PredictionCard 분기와 `product_knowledge_excerpt`의 PredictionCard 분기다. 측정한 팩 해시에서 PredictionCard만 바뀌었다.

| 대상 | 이전 | 이후 |
| --- | --- | --- |
| built PredictionCard 팩 | `adb5fd9d0c6c8a8d320e76525993e2574e8de3d0aba77ee29d67ec0f2de7b3d8` | `40def89976955df4dd67a9a26c6021f1b9f12e02bd0a5a57e8972dee87df30fa` |
| 그 외 측정 패널 11개 | v1 이후 표와 같음 | 같음 |

방법론 질문 「로그로그 역변환 방법론」excerpt에서 문장 「반응 척도: 선형」은 PredictionCard에만 있다. RegressionCard와 RecommendationCard excerpt 해시는 서로 같고 그 문장이 없다.

비교 원문은 `tasks/AI-CTX-002/COMPARE.md`의 「보완 v1」절이다. 호출 5회. 질문 2와 선형 「범위가 너무 넓은데?」는 validation pass다. S1, 질문 7, 로그 「범위가 너무 넓은데?」는 HTTP 503, `error_code` provider_unavailable, 답은 「AI 서비스의 응답을 받지 못했습니다.」이다. 상한이 5회라 다시 호출하지 않았다.

공용 저장소 `ingest_opus.py`는 종료 코드 2, 「push 거부 + 미커밋 파일 존재; rebase 없이 중단」이다. 로컬 main은 origin/main보다 7커밋 앞서 있고 8커밋 뒤다. 미커밋으로 보인 경로는 `tasks/AI-CTX-001/`, `tasks/AI-CTX-002/`, `tasks/IMP-UI-001/REVIEW.md`, `tasks/IMP-UI-001/REVIEW_재검수1.md`이다. rebase와 push는 하지 않았고 그 파일은 고치지 않았다.

이 브랜치는 origin/main보다 IMP-UI-001 병합 3커밋이 뒤에 있다. 그 커밋은 이 파일과 diff가 없어 이 브랜치에 병합하지 않았다.

### 부록. 다음에 볼 문장

이번 커밋은 아래를 고치지 않았다. 행 번호는 보완 후 `backend/app/ai/knowledge/product.py`다.

답 방식·순서 지시:

| 행 | 들어 있는 곳 | 문장 | 팩 |
| --- | --- | --- | --- |
| 40 | REGRESSION_LOGIC | 「현재 시세」「지금 가격」이라고 단정하지 말 것. … 좁히라고 안내한다 | built 전 패널. 방법론 excerpt |
| 41 | REGRESSION_LOGIC | 켜져 있다고 설명하지 말 것 | 같음 |
| 82 | RESIDUAL_DIAGNOSTICS | BP만 보고 「금액대에 따라 오차가 다르다」고 말하지 말 것 | built 전 패널. 방법론 excerpt |
| 84 | RESIDUAL_DIAGNOSTICS | 예측 정확도로 인용하지 말 것. … 우열로 말하지 말 것 | 같음 |
| 92 | NESTED_ADMIN_SCOPE | 「같은 식을 넓혔다」「같은 모형을 확대했다」고 설명하지 말 것 | built 전 패널 |
| 97 | NESTED_ADMIN_SCOPE | 단계 간 우열로 판정하지 말 것. … 유효하다고 말한다 | built 전 패널 |
| 100 | NESTED_ADMIN_SCOPE | 화면은 초점을 먼저 보여 준다 | built 전 패널. 화면 동작 서술 |
| 107 | RECOMMEND_LOGIC | 기대오차라고 말하지 말고, 연도와 건수, 확인 CV를 같이 말한다 | RecommendationCard, ModelSelectionCard, profile |
| 109 | RECOMMEND_LOGIC | 「이 패널에서는 Twin을 못 본다」고 하지 말고 Profile로 보내지 않는다 | 같음 |
| 119 | RECOMMEND_LOGIC | 탐색이 식을 몰래 덮었다고 설명하지 말 것 | 같음 |
| 143 | SANGKWON_REB | NOI 금액을 역산하지 말 것 | rent 팩. 상권 excerpt |
| 155 | SANGKWON_REB | (1−공실)을 곱하지 말 것 | 같음 |
| 203 | DOMAIN built | 상업만의 적합도와 우열을 단정하지 말 것 | built 전 패널 |
| 210 | DOMAIN collective | 포함됐다고 말하지 않는다. previous_conditions의 수치를 최신 결과로 설명하지 않는다 | collective 팩 |
| 248 | NEGATIVE land | 가격지수·시세를 말하지 않음 | land 팩 |
| 252 | NEGATIVE land | 몰래 뺀 표본처럼 말하지 않음 | land 팩 |
| 288 | NEGATIVE profile | 같은 창처럼 말하지 않음 | profile 팩 |
| 406 | format_nested_scope_answer | 화면은 초점을 먼저 보여 줍니다 | 기본 팩 밖. 중첩 질문 답변 |
| 459 | UI_HOWTO | 숫자를 보는 순서 … 이것을 먼저 안내 | 모든 앱·패널 팩 |
| 548 | format_howto_answer | 그다음에 회귀·코호트를 쓰면 됩니다 | 기본 팩 밖. howto excerpt |
| 712 | built_upper_scope 카드 | 모형 차이를 먼저 설명할 것 | built에서 panel이 있을 때. 빈 패널 해시에는 없음 |

근거에 없는 원본 키를 가리키며 말을 정하는 문장:

| 행 | 키 | 문장 | 팩 |
| --- | --- | --- | --- |
| 41 | time_adjust | 요청 time_adjust. 켜져 있다고 설명하지 말 것 | built 전 패널 |
| 109 | facts.stage2, twin_experiments, inspect_pool, research | 있으면 그 숫자를 인용한다. 「이 패널에서는 Twin을 못 본다」고 하지 말고 | RecommendationCard, ModelSelectionCard, profile |
| 165 | LIMITATIONS의 validation, cv_diagnostics, observation_unit, reason_code, requested_folds, completed_folds, eligible_n, evaluated_n, insufficient_sample 등 | mape가 없다고 표본 부족으로 추측하거나 학습 오차를 검증 오차로 바꾸지 않는다 | 모든 앱·패널 팩 |
| 210 | previous_conditions | 수치를 최신 결과로 설명하지 않는다 | collective 팩 |

## 보완2 v1

기준: 보완2 v1. 이 절은 보완2 커밋에 함께 있다. push, merge, 배포는 하지 않았다. 공용 저장소 ingest·rebase·push도 하지 않았다. origin/main의 IMP-UI-001은 이 브랜치에 병합하지 않았다. `git diff --stat origin/main...`의 이 브랜치 변경에는 `frontend*/`, `shared/`, `backend/app/built/`가 없다.

### R1. 설명 경로의 숨김

채팅과 설명이 `prediction_amounts_hidden` 하나를 쓴다. 숨김이면 번들의 추정값·PI·CI 다섯 값을 비우고, 서사와 요약에는 `화면 표시: 추정금액 숨김, 사유: 외삽 수준 N`만 남긴다. LLM 합성에 넘어가는 번들과, 설명 후 숫자 대조에 쓰는 화면 스냅샷도 같은 함수로 그 다섯 값을 뺀다. 시험은 LLM을 쓰지 않는 `handle_explain`과, 호출을 가로챈 LLM 분기 둘 다에서 금액 토큰이 0개다.

### R2. 부호 판정

`nonpositive_estimate` 또는 `negative_lower_bound`가 있으면 그 불리언을 따른다. 둘 다 없는 구형 문맥만 반올림 전 원값으로 본다. 0.49만원과 음수 하한은 서버 플래그가 있을 때와 없을 때 모두 「구간 하한이 0 미만이다」이고, 「단정해 말하지 말고」는 붙지 않는다.

### R3. 범위 수준 문장

바꾸기 전:

```
예측 화면의 범위 수준은 근거 항목 '범위 수준 N%'에 있다. N은 70·80·95 중 하나다. 그 항목이 없으면 수준 숫자는 근거에 없다. 범위의 금액은 근거에 있는 값이다. 없는 값을 95로 채우지 않는다
```

바꾼 뒤:

```
예측 화면의 범위 수준은 근거 항목 '범위 수준 N%'에 있다. N은 70·80·95 중 하나다. 그 항목이 없으면 수준 숫자는 근거에 없다. 범위의 금액은 근거에 있는 값이다
```

빈 수준을 95로 등록하지 않는 동작 시험은 그대로다. 금칙어 시험은 「채우지 않는다」와 `(채우|말하|붙이|안내하|제시하)지 않는다`를 잡는다.

### 시험과 해시

`test_ai_ctx_002_prediction_evidence.py`, `test_built_interval_narrative.py`, `test_built_p1_audit_fixes.py`, `test_ai_gateway.py`, `test_ai_planner.py`, `test_land_ai_dialogue.py`: 210 passed, 5 skipped.

팩 해시에서 PredictionCard만 바뀌었다. 이전 `40def89976955df4dd67a9a26c6021f1b9f12e02bd0a5a57e8972dee87df30fa`, 이후 `b35a5d594d6ca7297f902bf284e63dadd2e09d2a56badb2c87cdf9a74163b8a6`. 나머지 측정 패널은 보완 v1 이후와 같다. 방법론 excerpt의 「반응 척도: 선형」도 PredictionCard에만 있다.

### 비교와 503

`tasks/AI-CTX-002/COMPARE.md`의 「보완2」절. 모델 gpt-6.1-terra, effort low. S1, 질문 7, 로그 「범위가 너무 넓은데?」를 각 1회 호출했다. 합 3회. 503은 0회이고 재시도는 없다. 시각은 2026-12-02T23:28:50+09:00, 23:28:57+09:00, 23:29:07+09:00. 셋 다 validation pass다.

이전 결과 재생, 0.80000001 허용 오차, 부록의 다른 지시문은 이번에도 고치지 않았다.
