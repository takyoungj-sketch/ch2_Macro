# IMP-010 결과 v2

상태: 구현 완료, 정밀 검수 대기  
브랜치: `cursor/imp-010-ledger-always-on`

## 1. 관문 결과

### G1 속도

기준판 `origin/main` `ef745d4dca3c9f2ede47ad21d334ff7bbd852d28`의 기존 측정 결과를 승계한다. 시군구 네 범위의 거래목록·통계·필터 집계는 결합 전후 증가량이 +0.5초·+30% 기준 안이었다. 전국 단독·다가구 회귀는 기존 엔진의 측정 제한 초과로 완료하지 못한 범위 밖 항목이다.

### G2 중복

기준 측정에서 네 범위 모두 결합 전후 거래 수와 `transaction_hash` 집합이 동일했다. 전국 단독·다가구도 603,141건 대 603,141건으로 동일했다. 이번 변경은 `LEFT JOIN` 투영 CASE만 추가했으며 원장·대장 행을 변경하거나 새 JOIN 카디널리티를 만들지 않는다.

### G3 시점

기준 측정의 결합 행 510,269건 중:

- 개별공시지가 기준연도 > 계약연도: 0건
- 사용승인연도 > 계약연도: 405건

이번 구현은 `backend/app/built/enrichment_join.py`의 `wrap_tx_enrichment` 투영 한 곳에서 `e.approve_year > s.contract_year`이면 `structure_group`과 `approve_year`를 모두 `NULL`로 만든다. 같은 연도는 유지한다. `zone_type`, 계약연도 용도지역, `assessed_land_price`, `assessed_land_price_year`, 연결 배지는 그대로 둔다. 원장과 `built_transaction_enrichment` 표는 UPDATE하지 않는다.

G3-a — 구조 값의 시점:

- `db/068_built_transaction_enrichment.sql`의 결합 표에는 `structure_group`과 `approve_year`가 있고 사용승인 일자 열은 없다.
- `pipeline/built/recover_from_parcel.py`는 `2024-09`, `2025-07`, `2026-07` 스냅샷을 `time_fallback` 정책으로 결합한다.
- `pipeline/built/snapshot_policy.py`의 `pick_snapshot_series`가 계약연도·월에 맞는 스냅샷을 우선 고르고, 해당 스냅샷에서 실패한 경우 단일 필지로 확인되는 다른 스냅샷을 fallback으로 사용한다.
- 따라서 현재 대장 단일값이 아니라 계약시점 스냅샷 우선 값이다. fallback 또는 이후 스냅샷에 의존한 행에서는 계약 뒤 증축·구조 변경이 남을 가능성이 있으나 이번 범위에서 추가 수정하지 않는다.
- 사용승인 일자가 표에 공급되지 않으므로 비교 단위는 연도이며, 같은 연도는 결측 처리하지 않는다.

G3-b — 405건 분해:

| 구분 | 건수 |
|---|---:|
| 상가 | 137 |
| 공장 | 84 |
| 단독 | 160 |
| 다가구 | 24 |
| A1 | 351 |
| A2 | 54 |
| 차이 1년 | 269 |
| 차이 2년 | 56 |
| 차이 3년 이상 | 80 |

차이 3년 이상은 80/405(19.8%)로 절반 조건에 걸리지 않았다. 사용승인 일자 열이 `built_transaction_enrichment`에 없으므로 일자 비교 건수는 산출 불가이며, 이를 연도 1월 1일로 대체하지 않았다. 원자료 CSV는 `D:\ch2\_agent_tmp\cursor-imp\imp-010\g3b_measure.csv`에 저장했다.

### G4 사전통계

- `/stats/scope`는 `built_scope_stats` 사전 집계를 읽고 `zone_types` 파라미터를 받지 않는다. 결합값 필터를 적용하지 못하므로 이번 범위에서 제외했으며 새 집계표를 만들지 않았다.
- `/meta/filters`는 `built_transactions` 원장의 DISTINCT를 읽는다.
- 지역 칩 API는 원장 지역 집계를 사용하며 결합 플래그가 없다.
- `/filters/scope`는 기본 `enrich=true`이고 용도지역 집계는 `wrap_tx_enrichment` 결과를 사용한다.
- 거래목록·CSV·회귀·coverage는 결합 기본값을 사용한다. `enrich=false`는 명시 요청 시 진단용으로만 남겼다.
- `/stats/scope`가 용도지역 필터를 받지 않으므로 단독·다가구 용도지역 조건의 기본통계 건수와 거래목록 건수 차이는 해당 API에서 산출하지 않았다. 후속 과제 C-STATS 근거로 남긴다.

## 2. 기준판·커밋·제품 변경

- 기준판: `origin/main` `ef745d4dca3c9f2ede47ad21d334ff7bbd852d28`
- ingest: `python scripts\ingest_opus.py` 실행, 종료 코드 0, 받은편지함 비어 있음
- WIP 커밋: `90fd9491` — `wip(imp-010): checkpoint partial coverage implementation`
- 제품 커밋: `e27dab40` — `feat(imp-010): guard future ledger attributes and show coverage`
- 작업 worktree: `D:\ch2\ch2_Macro-cursor-imp-010`
- 시험 Python: `D:\ch2\ch2_Macro-ledger-20261110\clean-main-results-20261111\backend-venv\Scripts\python.exe`
- 주요 변경 파일: `backend/app/built/enrichment_join.py`, `backend/app/built/enrichment_policy.py`, `backend/app/built/regression/engine.py`, `backend/app/built/router.py`, `frontend-built/src/App.tsx`, 관련 회귀·결합 시험
- `shared/`, `collective/`, 토지, AI 문맥 코드는 변경하지 않았다.

서버 변경:

1. 거래목록·CSV·`/filters/scope`·회귀 request의 기본 결합을 상시 `true`로 유지했다.
2. `wrap_tx_enrichment`에 계약연도와 사용승인연도 비교 CASE를 추가했다.
3. coverage의 `variables`에 사용승인연도 유효 건수도 포함하고, 구조 값은 시점 CASE 이후의 값으로 계산한다.
4. `drop_gain`은 선택 변수 하나만 제거한 뒤 나머지 선택 변수와의 공동 결측으로 계산한다.
5. 회귀 응답과 coverage에 `sample_composition`을 넣고, UI에서 건수·금액 중앙값·계약연도·유형 구성을 표시한다.

화면 변경:

- 동의 모달과 `pendingLedgerVariable`의 실제 사용 경로는 WIP에서 제거된 상태를 유지한다.
- 실거래/대장 고정 그룹과 고정 75.0% 문구를 사용하지 않는다.
- coverage 갱신 중 이전 수치를 흐리게 표시한다.
- 30% 이상 감소 시 분석 가능 표본과 `drop_gain`을 주의색으로 표시한다.
- 빠지는 거래가 없으면 표본 구성 접기를 숨긴다.

## 3. 표본 수·회귀·화면 검증

### 표본 수 일치

coverage 계산은 회귀 엔진의 `_build_design_matrix`를 직접 호출한다. 단위 시험에서 공동 결측이 겹치는 `drop_gain`, 범주형 미상 유지, 제외 거래 0건 composition을 확인했다.

전체 범위 4개와 구지면·변수 조합 6개·결측 정책 2개·IQR on/off의 HTTP 대조표는 서버 화면을 띄운 상태에서 아직 수행하지 않았다.

### 회귀 불변

`tests/test_built_regression_design.py`, `tests/test_built_p3_sample_policy.py`, `tests/test_built_p4_display_fixes.py`: **33 passed, 6 warnings**. 기본값이 상시 결합으로 바뀐 의도된 변경에 맞춰 기존 “동의 없음” 회귀 시험은 `enrich=False`를 명시하도록 조정했다.

대장 변수를 사용하지 않는 4개 범위의 전후 계수·R²·MAPE·CV·예측값 완전 대조는 아직 수행하지 않았다.

### 변경 결과 목록

용도지역 필터·더미를 사용하는 경우의 전후 n·지표 변화 표는 `/stats/scope` 제외 API의 실서버 대조 뒤 작성한다. 이번 코드 변경 자체는 용도지역 표시·필터의 결합 경로를 유지하고, 미래 사용승인 행의 구조·승인연도만 결측으로 바꾼다.

### 미상 더미

구지면·충북 청주시·대구 달성군의 상가 + 단독·다가구 혼합, 미상 유지, 용도지역 더미의 실제 유형 구성은 HTTP 회귀 대조에서 아직 산출하지 않았다.

### 화면 간 일치

검증 대상은 거래목록 = `/filters/scope` = 회귀 coverage `base_n`이다. `/stats/scope`는 G4 사유로 제외했다. 실제 API 간 동일 조건 대조는 아직 수행하지 않았다.

## 4. 시험 결과

### 통과

- 결합·정책·거래 필드·coverage 단위 시험: **19 passed**
- 회귀 설계·표본 정책·표시 회귀 시험: **33 passed, 6 warnings**
- 읽기 전용 DB G3 분해: **405건 확인**
- 읽기 전용 DB projection 확인: 미래 사용승인 행에서 구조·승인연도 `NULL`, 용도지역·공시지가 유지
- `git diff --check`: 통과
- IDE lint: 오류 없음

### 실행 차단·미수행

- 광범위 offline 시험은 지정 기존 venv에서 `psycopg`가 없어 12개 모듈 수집 단계에서 중단됐다. 의존성 설치는 하지 않았다. 따라서 기준판 `ef745d4d`와의 실패 ID 비교는 완료로 표시하지 않는다.
- `npm run build`는 이 PC에 `node`/`npm`과 `frontend-built/node_modules`가 없어 실행할 수 없었다. `tsc --noEmit`·Vite build·기존 프런트 시험은 미수행이다.
- 실제 브라우저 렌더·화면 캡처는 프런트 빌드 도구 부재로 미수행이다.

## 5. v1 6절 — 바꾸지 않은 것

- 회귀 적합·CV·IQR·자동 제외 규칙은 변경하지 않았다.
- 원장 우선, 계약연도 스냅샷 우선, A1/A2 연결, `supply_hold` 제외 규칙은 유지했다.
- 원장 UPDATE, 새 DB 구조·집계표, `collective/`, 토지, `shared/`, AI 문맥 코드는 건드리지 않았다.
- 거래목록의 기존 열 순서·정렬·CSV 형식은 유지했고 결합 열의 기본 공급만 상시화했다.

## 6. v1 7절 — 안전·운영

- 의존성 설치, 관리자 권한, DB 구조 변경, 원장·대장 UPDATE를 하지 않았다.
- G3 측정 CSV만 `D:\ch2\_agent_tmp\cursor-imp\imp-010\`에 저장했다.
- 백엔드 서비스 재시작·정적 파일 배포는 하지 않았다.
- 제품 변경은 worktree 브랜치에만 커밋했으며 공용 본체에는 직접 쓰지 않았다.

## 7. v1 8절 — 문안·배포 제안

- D-051 개정 문안: `기본 끔·동의` → `상시 결합·원장 우선·출처 도움말`
- 공지 문구 제안: `실거래 원장과 건축물대장을 가능한 거래에 상시 결합하고, 변수별 충족률과 분석 가능 표본을 함께 표시합니다.`
- AI 전달 필드: `sample_composition`
- 배포 제안: 백엔드 재시작 후 `frontend-built` 정적 파일을 배포하고, 거래목록·필터 집계·coverage `base_n`의 동일 조건을 확인한다.

## 8. 병합·원격 상태

제품·결과 문서는 현재 작업 브랜치에만 있다. 프런트 도구 부재와 광범위 시험 수집 차단으로 정밀 검수 전 병합·push는 보류한다.

- 결과 문서 커밋: `e9c41aa7`
- 공용 main 병합 커밋: 대기
- push 후 로컬·원격 동일 커밋: 대기
