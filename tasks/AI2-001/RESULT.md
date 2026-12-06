# AI2-001 ② A 구현 결과

- 브랜치: `cursor/ai2-001`
- 작업 worktree: `D:\ch2\ch2_Macro-cursor-ai2-001`
- 구현 범위: A1~A7
- 제품 `main` 직접 push: 하지 않음

## ingest

공용 저장소에서 `python scripts\ingest_opus.py`를 먼저 실행했다.

- 종료 코드: `1`
- 원격 대비 공용 local `main`: `behind=10`
- 미추적 파일: `tasks/AI-LAB-001/T_평가표본 - 복사본.md`
- 위 원본은 읽기·수정·이동하지 않았다.

## 구현 내용

- `backend/app/ai2_screen/`
  - 관리자 전용 `/api/lab/ai2/status`, `/api/lab/ai2/ask`
  - `FEATURE_AI2_SCREEN=admin`일 때만 활성화되며 기본값은 `off`
  - 기존 `backend/app/ai2/**`와 `/api/lab/ai2/turn`은 수정하지 않음
  - built 거래 행을 조회 조건으로 다시 읽고, 주소·지번·ID·hash·buyer/seller·건물 key를 SELECT/프롬프트/로그에서 제외
  - 전체 행이 2,000건을 넘으면 SHA-256 고정 seed로 2,000건 샘플
  - 이미지 PNG/JPEG 최대 4장, 장당 10MB, 서버 저장 없음
  - luna 고정, `image_detail=high`, 출력 2,000 tokens
  - 250,000 prompt-token 상한 및 월 8,000원 경고·10,000원 중단 관문
  - 질문·답·검증·토큰·비용·시간·행 수·이미지 수를 월별 JSONL로 기록
  - 숫자 근거 불일치와 R²/조정 R² 라벨 불일치를 답변 수정 없이 경고
- `shared/ai2-screen/Ai2ScreenButton.tsx`
  - 복합 회귀 헤더의 관리자 전용 AI2 버튼
  - Ctrl+V 이미지 붙여넣기·파일 선택·미리보기 개수 제한
  - 운영 AI 버튼·세션과 분리
- `frontend-built/src/App.tsx`
  - 운영 AI에 전달하는 현재 context는 그대로 사용
  - built 회귀의 조회 조건만 별도 query scope로 거래 행 조회에 사용
- `tasks/AI2-001/RESULT.md`

## 검증

성공:

- Python `compileall`: 성공
- `git diff --check`: 성공
- `python -m pytest backend/tests/test_ai2_screen.py -q`: **5 passed**
- 비식별 표본·고정 seed·프롬프트 순서·R² 라벨 경고 회귀 시험 추가
- 운영 경로 `backend/app/ai/**`, `shared/ai-assistant/**` diff: 0

환경상 실행하지 못한 항목:

- Python 환경에 `fastapi`가 없어 FastAPI route import/integration test를 실행하지 못했다. 순수 AI2 회귀 시험 5건은 실행했다.
- `frontend-built`에 `node_modules`가 없어 `npm run build`의 `tsc` 단계가 실행되지 않았다.
- API key·built DB를 사용한 실제 AI 호출은 하지 않았다. 따라서 실제 token/cost와 1~3회 local 호출 결과는 아직 기록되지 않았다.
- 운영 서버·운영 DB는 실행하지 않았다.

## 로컬 확인

의존성 설치와 서버 기동 후 다음 설정으로 확인한다.

- backend: `CH2_LOCAL_DEV_ACCESS=1`, `CH2_DEPLOY_ENV=local`, `FEATURE_AI2_SCREEN=admin`
- 복합 화면: `http://127.0.0.1:5174/built/`
- 볼 것: 회귀 실행 → AI2 버튼 → 질문 `이상해 보이는 거래가 있어?` → 캡처 1장 첨부 → 답변 아래 검증 상태·토큰·비용
- gate off 또는 비관리자에서는 `/api/lab/ai2/status`가 403이고 버튼이 보이지 않아야 한다.

## 운영 AI 불변 확인

변경 전후 `git diff -- backend/app/ai shared/ai-assistant`는 비어 있다. 운영 AI-CTX-004 기준 목록도 그대로다.

- `RegressionCard`: `4a0d615e5743`
- `RegressionScatterCard`: `31a21afc9224`
- `BuildingRegressionPanel`: `3d99b60b1830`
- `CommercialRegressionPanel`: `68ceccefdaa8`
- `PredictionCard`: `7b2f4a59d498`

이번 브랜치는 검수 전 상태이므로 공용 `main`에는 병합하지 않는다.

