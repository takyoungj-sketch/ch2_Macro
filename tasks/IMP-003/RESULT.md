# IMP-003 구현 결과

상태: **구현완료-검수대기**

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
- AI `test_built_interval_narrative.py` 5 passed. 수준 0.80 문장에 80이 있고 95가 없다. 수준이 없으면 95. 선형에만 고가 구간 문장. 경고를 3줄 채워도 외삽 문장이 남는다. 기존 예측 내러티브 시험 2건도 통과.
- 프런트 `node --test tests/intervalLevel.test.cjs tests/recommendationRefit.test.cjs`: 7 passed. 라벨 기본 95는 기존 문구와 같다. 70/80/95 범위 밖 문구, 선형 경고, 요청 본문에 수준.
- `frontend-built`에서 `tsc`(noEmit) 통과, `vite build` 통과(4.05s).

실DB (`service=ch2_ro`, `transaction_read_only=on`, 사용자 `ch2_ro`):

대전 중구·동구 상가, 기준월 2026-10, 창 3년. Local은 추천 log-log·연면적·대지면적, n=88. Twin1은 선택한 3곳을 더한 log-log·지역더미, n=137. 표본 중앙 입력 1건에 대해 제품 응답과 `summary_frame(obs_ci)` 역변환을 수준별로 비교했다. 조사의 leave-one-out 중앙 폭과는 다른 통계다.

| 사례 | 70% | 80% | 95% | 점추정 동일 | 폭 순서 | obs_ci 일치 |
|---|---:|---:|---:|---|---|---|
| Local | 폭 112,977만원 | 144,609 | 252,377 | 예 | 70<80<95 | 예 |
| Twin1 | 폭 116,352만원 | 151,343 | 279,829 | 예 | 70<80<95 | 예 |

## 남은 위험

- 로그인된 화면은 보지 못했다. **화면 눈검수 필요.** 선택 기본이 80인지, 수준을 바꾸면 숫자만 다시 계산되는지, 선형일 때만 고가 문장이 나오는지를 보면 된다.
- 선형 모형의 상위 금액대 적중 부족은 문장으로만 알린다. 구간 계산은 그대로다.
- 서버 기본은 95다. 복합 PredictPanel만 80을 보낸다. 그 외 호출이 필드를 비우면 예전 폭이다.
- 공용 라벨의 인자 기본값은 95다. `explain`을 넘기는 호출은 복합 결과 카드뿐이다.
