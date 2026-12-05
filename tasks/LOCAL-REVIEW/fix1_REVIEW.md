# LOCAL-REVIEW fix1 검수

검수일: 2026-12-05 KST

## 판정

**통과**

코드 수정·Macro main 병합은 하지 않았다. 이 커밋은 검수 결과 문서만 추가한다.

## 1. 대상 브랜치

- fix1 결과 문서가 기록한 구현 커밋: `495f9eca903ec4b570a67a1c9ffdf137ec7017cc`
- `origin/codex/local-review-fix1` HEAD: `495f9eca903ec4b570a67a1c9ffdf137ec7017cc`
- 기준: `bb823993e992a29907fb99380948b4aec1529e07`
- 결과 문서와 브랜치 끝이 일치한다.

## 2. 검수 항목

### auth status 계약

`d2e57719`와 fix1의 플랫폼 DB 경로를 비교했다.

- 익명 OFF: `{"logged_in": false, "providers": ...}` 키가 동일하다.
- 로그인 OFF: `logged_in`, `id`, `nickname`, `role`, `providers` 키가 동일하다.
- ON일 때만 `local_dev_access: true`가 추가된다.
- 플랫폼 DB 없는 fallback도 같은 조건부 키 규칙을 따른다.

따라서 운영 스위치 OFF 응답에 `local_dev_access`가 붙는 차단 문제는 해결됐다.

### 로컬 접근 판정

`backend/app/local_dev_access.py`에서 다음을 확인했다.

- `CH2_LOCAL_DEV_ACCESS=1`과 `CH2_DEPLOY_ENV=local`이 모두 필요하다.
- API 토큰이 설정되면 거부한다.
- 요청 클라이언트는 `127.0.0.1` 또는 `::1`만 허용한다.
- 요청 URL은 HTTP이고 loopback host여야 한다.
- `Forwarded`, `X-Forwarded-For`, `X-Forwarded-Host`, `X-Forwarded-Proto`, `X-Real-IP`, `X-CH2-Proxy-Token`이 있으면 거부한다.
- production, 스위치 OFF, 외부 IP에서는 열리지 않는다.

### 변경 범위

`git diff --stat bb823993..495f9eca` 결과는 다음 5개 파일뿐이다.

```text
 backend/app/local_dev_access.py
 backend/app/main.py
 backend/app/platform/auth_router.py
 backend/tests/test_local_dev_access.py
 tasks/LOCAL-REVIEW/로컬확인방법.md
```

통계는 62 insertions, 28 deletions이며, 인증 판정·auth status·시험·확인 문서 범위를 벗어난 파일은 없다.

## 3. 시험

다음 관련 시험 전체를 저장소 백엔드 가상환경으로 실행했다.

```text
tests/test_local_dev_access.py
tests/test_feature_gates.py
tests/test_feature_gates_ai.py
tests/test_product_gate.py
tests/test_ai_allowances.py
```

결과: **103 passed**, 10 warnings. 실패는 없었다.

추가로 플랫폼 DB 없는 fallback의 ON/OFF 응답을 메모리 내 HTTP로 확인했다. DB 쓰기는 하지 않았다.

## 4. 포트 정리와 재기동

### 중단한 기존 서버

기존 LOCAL-REVIEW에서 남아 있던 다음 서버를 중단했다.

- 5173, 5174, 5175, 5177, 5178, 5179, 5180: `D:\ch2\ch2_Macro`의 기존 Vite 서버
- 8000: 기존 Uvicorn 서버. 기존 프로세스의 작업 디렉터리는 확인할 수 없었고, LOCAL-REVIEW가 시작한 이전 서버로 식별했다.
- 5176: 리스너 없음

다른 IMP-009·SIM-003 작업 서버는 확인되지 않았고 건드리지 않았다.

### 현재 유지 중인 fix1 서버

모두 `127.0.0.1`에서만 듣고 있으며, T가 볼 수 있도록 켜 두었다.

| 포트 | 프로세스 | 실행 경로 |
|---:|---|---|
| 5173 | Vite | `D:\ch2\ch2_Macro-codex-local-review-fix1\frontend` |
| 5174 | Vite | `D:\ch2\ch2_Macro-codex-local-review-fix1\frontend-built` |
| 5175 | Vite | `D:\ch2\ch2_Macro-codex-local-review-fix1\frontend-collective` |
| 5176 | 없음 | — |
| 5177 | Vite | `D:\ch2\ch2_Macro-codex-local-review-fix1\frontend-profile` |
| 5178 | Vite | `D:\ch2\ch2_Macro-codex-local-review-fix1\frontend-rent` |
| 5179 | Vite | `D:\ch2\ch2_Macro-codex-local-review-fix1\frontend-lab` |
| 5180 | Vite | `D:\ch2\ch2_Macro-codex-local-review-fix1\frontend-insight` |
| 8000 | Uvicorn | `D:\ch2\ch2_Macro-codex-local-review-fix1\backend` |

백엔드는 `CH2_LOCAL_DEV_ACCESS=1`, `CH2_DEPLOY_ENV=local`로 실행했다. 기존 로컬 의존성 폴더를 worktree의 `node_modules` junction으로 연결했으며 패키지 설치나 소스 복사는 하지 않았다.

## 5. 5174 복합 화면

`http://127.0.0.1:5174/built/`를 브라우저에서 확인했다.

- HTTP 200 및 복합 화면 로드 성공
- 변수 선택 묶음의 체크박스 **9개** 확인:
  연면적, 대지면적, 연식, 도로조건 더미, 용도지역 더미, 건축물용도 더미, 구조 더미, 개별공시지가, 유형 더미
- DOM의 정확한 문자열 `실거래자료`는 없음
- AI 어시스턴트 버튼과 회귀 화면이 표시됨

## 6. T가 볼 주소

- 토지: http://127.0.0.1:5173/land/
- 복합: http://127.0.0.1:5174/built/
- 집합: http://127.0.0.1:5175/collective/
- 지역프로필: http://127.0.0.1:5177/profile/
- 임대: http://127.0.0.1:5178/rent/
- 관리자: http://127.0.0.1:5179/lab/
- Macro Insight: http://127.0.0.1:5180/insight/
