상태: 구현완료-Cursor검수대기 | ID: IMP-002 | 2026-11-29

# IMP-002 잔차 그래프 축소와 IMP-001 후속 소수정

기준 main은 `1b0dc5a29db6882cd491c3febdeefe780c68dd5b`다. `f952eef95182bbbd460a0172e04f24a22ca7f0e1`이 그 main에 들어 있다. 브랜치는 `codex/imp-002-residual-chart-and-followups`, 작업 폴더는 `D:\ch2\ch2_Macro-codex-imp-002`다. 병합·push·배포는 하지 않았다.

## 커밋

| 단위 | 커밋 | 내용 |
| --- | --- | --- |
| U1 | `74be4ffeb35889abb7910437fbe423b01805ccaa` | 금액대별 오차 그래프 축소 |
| U2 | `dba4bba260000cc695b7ddab03d986c5817b1d3e` | 409 서버 문구와 다시 실행 안내 |
| U3 | `43f0a7cf2597ea944f3ea1ac62bd967979196300` | 통합회귀 재적합 지역 수 상한 |

## 변경 파일

- U1: `frontend-built/src/components/ResidualDiagnosticsCard.tsx`, `frontend-built/src/utils/residualScatter.ts`, `frontend-built/tests/residualScatter.test.cjs`
- U2: `frontend-built/src/api/client.ts`, `frontend-built/src/components/RecommendationModal.tsx`, `frontend-built/src/components/PredictPanel.tsx`, `frontend-built/src/utils/regressionConflict.ts`, `frontend-built/tests/regressionConflict.test.cjs`
- U3: `backend/app/built/regression/engine.py`, `backend/tests/test_pool_refit_region_cap.py`

금액대별 오차 산점도는 `ResidualDiagnosticsCard` 안에만 있다. 호출은 `App.tsx`의 회귀 결과 한 곳이다. `RegressionScatterSection`의 산점도 3종은 다른 컴포넌트라 바꾸지 않았다.

## 크기

이전 차트는 viewBox `460×110`을 가로 전체로 늘려, 넓은 화면에서 높이가 약 430px까지 커지고 눈금 글자(viewBox 9단위)도 함께 커졌다.

| 항목 | 이전 | 이후 |
| --- | --- | --- |
| 차트 높이 | 화면 폭에 비례, 넓은 화면에서 약 430px | 240px 고정. 상한도 240px |
| 축 글자 | viewBox 9단위가 폭에 따라 확대 | 12px |
| 점 | viewBox 반지름 2.2, 범위 밖 1.6이 폭에 따라 확대 | 5px, 범위 밖 4px |
| 점선 | viewBox 두께 0.5가 폭에 따라 확대 | 1px 점선 |

표시범위, ±100% 점선이 되는 눈금 규칙, 범위 밖 붉은 점, 점 툴팁, 아래 분위 표의 계산과 문구는 그대로다.

## 409

상태 409이고 `detail`이 문자열이면 그 문구를 보여 주고 `모형 탐색을 다시 실행하세요.`를 붙인다. 대상은 모형 탐색 모달의 추정 적합 오류 세 곳과 추정 패널이다. API 클라이언트는 409의 `error.message`만 서버 detail로 바꾼다. 다른 상태 코드는 이전 문구를 유지한다.

## 지역 수 상한

선택 지역 상한은 10곳(`MAX_BUILT_ANALYSIS_UNITS`)이고 Twin 상위는 5곳(`STRUCTURE_TOP_K`)이다. 정상 풀은 최대 15곳이고, 확인된 Twin1 풀은 10곳이다. 거짓 거부를 피하려고 상한은 그 두 배인 30곳으로 뒀다. 지역 코드는 요청의 `region_codes`에 있고 `pool_refit`이 있을 때만 이 경로로 읽는다. 30곳을 넘기면 원장 조회와 서명 검증 전에 ValueError가 나고, 라우터는 이를 400으로 돌려준다. `pool_refit`이 없는 호출은 이 검사를 타지 않는다.

## 시험

| 구분 | 결과 |
| --- | --- |
| 프런트 단위시험 | 27 passed. 기존 24건에 산점도 1건, 409 2건이 더해졌다 |
| `tsc && vite build` | 통과 |
| 백엔드 묶음과 신규 시험 | 101 passed, 2 skipped. 기존 묶음은 로컬 DB가 없어 2건이 skip됐고, 신규 3건(10곳 통과, 중복 제외, 31곳 거부)이 통과했다 |
| 실DB | 하지 않았다. Twin1 10곳은 상한 30 아래라 걸리지 않는다 |

화면 눈검수 필요. 인증된 회귀 결과 화면에서 금액대별 오차 카드의 높이와 글자를 확인해야 한다.
