# IMP-003 구현 결과

상태: **구현완료-재검수대기**

기준 main: `08f7d484f4dc8b0f8144b0acc1f7a132b8304805` (PAY-003-A가 합쳐진 원격 main. 조사 기준 `6bf0af3b`의 이후이며 IMP-001·IMP-002를 포함한다).

브랜치: `cursor/imp-003-interval-level`

작업 폴더: `D:\ch2\ch2_Macro-cursor-imp-003`

push·병합·배포하지 않았다.

| 단위 | 커밋 | 내용 |
|---|---|---|
| U1 | `25606205c9ad45c771b3a782de0262367ccdc4d3` | 요청 `interval_level`(0.70/0.80/0.95, 없으면 0.95). 응답에 사용한 수준. 서명은 그대로 |
| U2 | `9074ba8fc716bae3eecdad825f9c3d015547e7d4` | 화면 선택 70/80/95, 기본 80. 라벨·범위 밖 건수·읽는 법. 선형 경고. 공용 라벨 기본값은 95 |
| U3 | `938d5a90c9240d5c71f8a837b41d2e0dd36ca47d` | AI가 고른 수준을 말하고, 외삽·선형 한계·평균 보정이 경고 3줄에 잘리지 않음 |

## 변경 파일

- `backend/app/built/schemas.py`, `backend/app/built/regression/engine.py`
- `backend/tests/test_built_predict_interval_level.py`, `backend/tests/test_built_interval_narrative.py`
- `backend/app/ai/prediction_narrative.py`, `backend/app/ai/built_explain.py`, `backend/app/ai/orchestrator.py`, `backend/app/ai/knowledge/product.py`
- `shared/stats-glossary/statisticalEstimateCopy.ts`, `StatisticalEstimateNote.tsx`, `index.ts`
- `frontend-built/src/components/PredictPanel.tsx`, `BasicPredictionResult.tsx`, `PredictionIntervalGuide.tsx`, `StatsGlossaryHelp.tsx`
- `frontend-built/src/utils/intervalLevel.ts`, `builtAnalysisHelp.ts`, `builtHelpPresentation.ts`
- `frontend-built/src/types.ts`, `frontend-built/tests/intervalLevel.test.cjs`

집합·토지·집합상가·지역회귀 엔진과 `frontend/src` 토지 문구는 바꾸지 않았다.

## 시험

합성:

- 백엔드 `test_built_predict_interval_level.py`와 기존 `test_built_predict_duan.py`: 9 passed. 필드 없음은 명시 0.95와 같은 점추정·구간, 70<80<95 폭, 허용 외 값 422, 수준을 바꿔도 같은 서명으로 통과, `pool_refit`도 같은 규칙.
- AI `test_built_interval_narrative.py` 5 passed. 이 결과는 보충 반영 전이다. 수준이 없으면 95라고 말하던 동작은 아래 보충에서 바뀌었다.
- 프런트 `node --test tests/intervalLevel.test.cjs tests/recommendationRefit.test.cjs`: 7 passed. 라벨 기본 95는 기존 문구와 같다. 70/80/95 범위 밖 문구, 선형 경고, 요청 본문에 수준.
- `frontend-built`에서 `tsc`(noEmit) 통과, `vite build` 통과(4.05s).

실DB (`service=ch2_ro`, `transaction_read_only=on`, 사용자 `ch2_ro`):

대전 중구·동구 상가, 기준월 2026-10, 창 3년. Local은 추천 log-log·연면적·대지면적, n=88. Twin1은 선택한 3곳을 더한 log-log·지역더미, n=137. 표본 중앙 입력 1건에 대해 제품 응답과 `summary_frame(obs_ci)` 역변환을 수준별로 비교했다. 조사의 leave-one-out 중앙 폭과는 다른 통계다.

| 사례 | 70% | 80% | 95% | 점추정 동일 | 폭 순서 | obs_ci 일치 |
|---|---:|---:|---:|---|---|---|
| Local | 폭 112,977만원 | 144,609 | 252,377 | 예 | 70<80<95 | 예 |
| Twin1 | 폭 116,352만원 | 151,343 | 279,829 | 예 | 70<80<95 | 예 |

## 보충 v1

계산 기본은 그대로다. 요청 필드를 비우면 엔진은 0.95로 계산하고 응답에 그 값을 채운다. 충돌한 부분은 AI 말버릇이다. 응답에 `interval_level`이 없으면 95라고 말하지 않는다.

| 항목 | 결과 | 내용 |
|---|---|---|
| B1 범위 밖 문장 | 반영 | “모형의 가정이 맞다면 … 10건 중 약 2건은 범위 밖일 수 있습니다”. 70은 약 3건, 95는 20건 중 약 1건. “반드시 벗어난다”는 문장은 없다 |
| B1 읽는 법 | 반영 | “수준은 모형의 이론적 포함 비율이며 실제 적중률을 보증하지 않는다”를 넣었다 |
| B1 선형 경고 | 반영 | “예측범위가 실제 가격 변동성을 충분히 반영하지 못할 수 있습니다. 로그 모형도 함께 확인하세요.” log·loglog에는 없다. “가능성이 높습니다”, “사례 확인”은 뺐다 |
| B1 선택 옆 고정 문장 | 반영 | “범위 수준을 바꿔도 … 범위의 폭만 달라집니다.”를 선택 바로 아래에 항상 표시 |
| B1 라벨 | 반영 | 복합 화면은 “80% 평균 추정범위”, “80% 개별 예측범위”. 공용 함수를 인자 없이 부르면 “95% 개별 거래 예측범위” 그대로다. 토지·집합 화면 파일은 수정하지 않았다 |
| B1 정규분포 곡선 | 반영 | 그리지 않았다 |
| B2 수준 읽기 | 반영 | AI는 응답의 `interval_level`만 읽는다. 없거나 비면 70·80·95를 말하지 않고 “표시된 범위의 수준 정보를 확인할 수 없습니다”라고 한다. 범위 금액은 그대로 말한다 |
| B2 평균·개별 | 반영 | 수준이 있으면 “N% 평균 추정범위”와 “N% 개별 예측범위”를 구분해 붙인다 |
| B2 넓은 범위 | 반영 | “너무 넓다”에는 당사자 사정·입지 미세차·관리상태·거래 동기를 먼저 말하고, 그다음 수준을 낮춰도 정확도가 오르지 않는다고 한다 |
| B2 제품 원칙 | 반영 | `product.py`에 “넓다고 나쁜 모형이 아니고, 좁다고 좋은 모형이 아니다. 폭과 실제 적중률을 함께 본다”를 넣었다 |
| B2 경고 3줄 | 반영 | 외삽·선형 한계·평균 보정은 앞 3줄 경고와 따로 붙는다. 기존 시험을 유지했다 |
| B3 적합·추천 불변 | 반영 | `test_level_does_not_change_fit_or_recommendation_inputs`. 같은 적합의 계수·R²·MAPE·CV-MAPE가 두 번 맞아 같고, 세 수준의 `y_hat`이 같다. `RegressionRunRequest`·`RegressionSelectionRequest`에는 `interval_level`이 없다 |
| B3 폭·422·생략 | 반영 | 기존 시험 유지. 70<80<95, 생략은 명시 0.95와 같은 숫자, 그 외는 422 |
| B3 다른 화면 회귀 | 반영 | 토지·집합상가·집합 예측과 IMP-002 `pool_refit` 시험 45 passed. 공용 라벨 기본 95 시험 통과 |
| B3 문구 시험 | 반영 | 80 문장에 “모형의 가정이 맞다면”과 “10건 중 약 2건”. 선형만 완화된 경고. log·loglog는 그 경고 없음. 선택 옆 “폭만 달라집니다” |
| B4 이분산·적중 보정 | 보류 | 구간 계산은 바꾸지 않는다. 기록만 |
| B4 집합·토지 선택 | 보류 | 다음 IMP-004. 이번 선택기는 복합 예측만 |
| B4 정규분포 도표 | 보류 | 가로 막대도 넣지 않았다 |

보충 후 시험:

- `test_built_predict_interval_level.py` `test_built_predict_duan.py` `test_built_interval_narrative.py`: 16 passed. 새 시험은 `test_level_does_not_change_fit_or_recommendation_inputs`, `test_missing_level_does_not_invent_a_number`, `test_wide_complaint_explains_variation_before_accuracy`, `test_level_80_is_conditional_and_95_is_not`.
- `test_land_regression_integrity.py` `test_commercial_regression_integrity.py` `test_collective_prediction_integrity.py` `test_pool_refit_region_cap.py`: 45 passed.
- `node --test tests/intervalLevel.test.cjs tests/recommendationRefit.test.cjs`: 7 passed. 문구 수정 후 `intervalLevel.test.cjs` 4 passed를 다시 확인했다.
- `tsc --noEmit` 통과, `vite build` 통과(4.17s).

## 보완 v1

검수 tip `24096e61`의 반환 지적만 고쳤다. 계산식, 토지·집합 문구, 공용 라벨 기본값 95는 그대로다.

| 지적 | 결과 | 커밋 | 내용 |
|---|---|---|---|
| R1 고정 80% 도움말 | 반영 | `bf272873` | 라벨 옆 팝오버는 현재 수준만 말한다. 70은 약 3건, 80은 약 2건, 95는 20건 중 약 1건. 정적 도움말은 세 수준을 같이 적는다. “처음 선택은 80%”처럼 기본값을 말하는 문장만 남겼다 |
| R2 예측 전용 지식 | 반영 | `236f539b` | 구간 수준 지침을 `PREDICTION_INTERVAL_LEVEL`로 빼 `PredictionCard`에만 붙인다. 회귀·추천 패널과 land·collective 팩에는 없다 |
| R3 HTTP 422 | 반영 | 이 기록과 같은 커밋 | `TestClient`를 쓰지 않는다. 요청 모델이 0.50·0.90·1을 거부하고 0.70·0.80·0.95와 빈 값은 받는다. `POST /built/regression/predict`의 본문 타입이 `RegressionPredictRequest`이고, FastAPI `get_request_handler`가 그 검증 오류를 `RequestValidationError`로 바꾸며 기본 핸들러가 422를 돌려준다 |
| R4 줄 끝 공백 | 반영 | 이 기록과 같은 커밋 | 브랜치·작업 폴더 줄 끝의 공백 두 칸을 뺐다 |

시험:

- 팝오버 본문 렌더: `predictionIntervalHelp`를 `react-dom/server`로 그려 70·80·95의 문장이 서로 다르고, 각 본문에 그 수준의 비율만 있음을 확인했다. `BasicPredictionResult`는 `level={intervalLevel}`을 넘긴다.
- 프런트 `node --test tests\*.cjs`: 32 passed. 검수 때 31건에 팝오버 시험 1건이 더해졌다.
- 백엔드 U1·AI·다른 화면 묶음: 62 passed. 검수 때 멈추던 422 시험은 요청 검증 계약 시험으로 바꿔 통과했고, 예측 패널 한정 시험 1건이 추가됐다.
- IMP-001·002 10개 파일: 98 passed, 2 skipped.
- `tsc --noEmit` 통과, `vite build` 통과(4.03s).

## 남은 위험

- 로그인된 화면은 보지 못했다. **화면 눈검수 필요.** 선택 기본이 80인지, 70·95로 바꾼 뒤 개별 예측범위 도움말이 그 수준만 말하는지, 선택 아래 고정 문장과 선형일 때만 나오는 완화된 경고를 보면 된다.
- 선형 모형의 금액대별 적중은 문장으로만 알린다. 한 사례를 모든 선형 모형의 성질로 말하지 않는다. 구간 계산은 그대로다.
- 서버 계산 기본은 95다. 복합 PredictPanel만 80을 보낸다. 필드를 비운 호출은 예전 폭이고, 응답에는 0.95가 채워진다. AI는 그 응답 값을 말한다. 응답에 수준이 없으면 숫자를 만들지 않는다.
- 공용 라벨의 인자 기본값은 95다. `explain`을 넘기는 호출은 복합 결과 카드뿐이다.
