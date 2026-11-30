# IMP-003-FIX1 결과

상태: **구현완료-검수대기** (지시서 v1, 2026-11-30)

브랜치: `cursor/imp-003-fix1-ai-level`

작업 폴더: `D:\ch2\ch2_Macro-cursor-imp-003-fix1`

기준: 최신 main `b05c23b55ca9db8b2500f2148ea73183a803b8e2`. 운영 커밋은 `DEPLOY_STATUS.md`의 `b2e26a355ebd5828ae30420922005abb293f1721`. 이 브랜치는 main 기준이라 운영 커밋보다 COL2-002·PAY-003-A·OPS-016을 더 포함한다. push·병합·배포하지 않았다. upstream은 떼어 두었다.

커밋: `4df0dcca9be773023ef0bffb79c6524fcc5a555e` — 예측 문맥에 고른 범위 수준을 남기고, 금액은 화면과 같은 만원 정수로 넘긴다.

이 기록은 그 다음 커밋이다.

## 원인

모델이 읽는 근거는 `answer_land`가 만드는 화면 근거 문자열이다. 금액은 여기까지 왔고, `interval_level`은 여기서 빠졌다.

- 예측 응답과 `buildBuiltPredictionContext`의 펼치기에는 `interval_level`이 있다. `prediction_diagnostics_from_facts`도 그 필드를 복사한다.
- 실제 전달은 `backend/app/ai/dialogue.py`의 `_prediction`이다. 이 함수가 `y_hat`·`pi`·`ci`·`n`만 근거에 넣고 `interval_level`은 넣지 않았다.
- 금액 소수는 같은 경로의 `ScreenEvidence.number`가 실수를 `.8g`로 적기 때문이다. 화면은 `Math.round` 뒤 정수 만원이다.
- 지식은 이미 “응답의 수준을 읽고, 없으면 단정하지 않는다”이므로, 필드가 빠진 채 금액만 맞으면 수준을 말하지 못한다. `product.py`는 바꾸지 않았다.
- 열린 모드 `soft_facts_snapshot`은 중첩 `facts["prediction"]`만 보고, PredictionCard 최상위의 `interval_level`은 보지 않았다.
- 질문 줄의 원코드(`commercial,detached`)는 프런트 `answerContextLabel`이 요청 전 `context.scope.asset_type`을 그대로 붙인 것이다. 답변 쪽은 이미 `_asset_ko`로 “상업업무·단독다가구”다. 표시만 맞췄고, 요청 코드는 그대로다.

## 고친 것

- `_prediction`은 단위가 `만원`일 때만 금액을 화면과 같은 반올림(0.5는 양수 방향)으로 정수화하고, `interval_percent`가 70·80·95로 읽을 수 있을 때만 `interval_level`을 `0.70`·`0.80`·`0.95`로 넣는다. 없거나 인식하지 못하면 키를 만들지 않는다.
- `만원/㎡`인 토지 지역회귀 예측은 금액도 수준도 그대로다.
- 열린 모드도 PredictionCard에 한해 같은 정수와 수준 문자열을 스냅숏에 넣는다.
- 프런트 예측 문맥은 펼친 뒤 `y_hat`·구간 끝을 `Math.round`하고 `interval_level`을 응답 값 그대로 둔다. 응답에 없으면 JSON에서 빠진다.
- 질문 범위 줄만 `displayAssetType`을 쓴다. 표는 `_asset_ko`와 같다.

구간 계산, API 응답 스키마, 모형 서명, 화면 배치, 토지·집합 패널은 바꾸지 않았다.

## 변경 파일

- `backend/app/ai/dialogue.py`
- `backend/app/ai/open_mode.py`
- `backend/app/ai/prediction_narrative.py`
- `backend/tests/test_built_interval_narrative.py`
- `frontend-built/src/api/aiContext.ts`
- `frontend-built/tests/intervalLevel.test.cjs`
- `shared/ai-assistant/AiAssistantPanel.tsx`
- `shared/ai-assistant/assetLabel.ts`

## 시험

- `test_built_interval_narrative.py`, `test_built_predict_interval_level.py`, `test_built_predict_duan.py`, `test_scope_asset_type_is_korean`: 22 passed.
- IMP-003·IMP-001/002 묶음(구간·서사·Duan·토지·상업·집합·풀·후보·표본잠금·2단계·archetype·p2·p5·twin·lab): 164 passed, 2 skipped.
- 프런트 `node --test tests\*.cjs`: 34 passed. 기존 32에 문맥 정수·수준, 질문 줄 유형 이름 2건.
- `tsc --noEmit` 통과. `vite build` 통과 (`dist/assets/index-B7HcAu9q.js`). `dist`와 `node_modules` 접합은 커밋하지 않았다.
- 70 선택 근거에 `interval_level: 0.70`, `38752.12`→`38752만원`, `26499.975`→`26500만원`, `30000.5`→`30001만원`. 80·95 문자열은 없다.
- 수준이 없으면 근거에 `interval_level` 키가 없고 금액만 정수다.
- 토지 지역회귀 `y_hat` 12.34는 소수 그대로이고 `interval_level`이 없다.
- 열린 모드 스냅숏은 `0.80`과 정수 금액. 수준이 없으면 키를 만들지 않는다.
- `product.py`는 이 커밋 diff에 없다. 이 트리에서 측정한 SHA256:
  - RegressionCard `da403d660a1329beca6a69b935358210f0c99dec8f678d3e828896c70bb0f5f6`
  - RecommendationCard `5370a14864e79e3508bdd5a80f7567effd2401dd4b8eec39dbff069d3206bde0`
  - ModelSelectionCard `5370a14864e79e3508bdd5a80f7567effd2401dd4b8eec39dbff069d3206bde0`
  - PredictionCard `8ac8f9d2311d1ce61f7c02eecbc685a0b0f3e9b429a3d598408bcb909759523c`
  - RecommendationCard와 ModelSelectionCard는 이번 변경 전부터 같은 지식 본문이다.
- 로그인 화면에서 “범위가 너무 넓다”를 묻지는 못했다. 로컬 `ch2_platform`에 `users` 테이블이 없어 로그인 세션을 만들지 못했다. 근거 객체 시험으로 갈음한다.

## Codex 검수 요청

검수 등급: 표준 (AI 문맥 데이터 경로 변경).

목적은 모든 잠재 위험 제거가 아니라 운영에서 허용할 수 없는 피해가 없는지 확인하는 것이다. 지적마다 발생 조건·피해 범위·복구 가능성·재현 근거를 적고 차단·조건부·개선으로 분류한다. 수정은 가능하면 기존 구조 안에서 하고, 승인 범위 밖의 구조 개선은 별도 제안으로 뗀다.

중점: `interval_level`이 실제 선택값과 같은지(표시값이나 고정값 80이 아닌지), 지식 해시 불변, 금액 반올림이 화면과 일치하는지.
