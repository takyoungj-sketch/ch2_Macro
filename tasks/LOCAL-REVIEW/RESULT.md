# LOCAL-REVIEW 결과

2026-12-05 KST 기준.

## 판정

1안(코드 수정 없음)은 사용할 수 없었다. 로컬 PostgreSQL의 `ch2_platform`에는 연결됐지만 테이블이 0개라 `users` 테이블과 관리자 계정이 없었다. 로컬 DB 초기화나 테이블 생성은 하지 않았다.

따라서 2안을 적용했다. `CH2_LOCAL_DEV_ACCESS=1`과 `CH2_DEPLOY_ENV=local`이 동시에 설정되고, 요청 클라이언트가 `127.0.0.1` 또는 `::1`인 HTTP 요청만 관리자 검수 요청으로 취급한다.

운영 기본값은 그대로다. `production` 환경, 스위치 OFF, 외부 클라이언트, HTTPS, 프록시 전달 헤더, API 토큰이 있는 요청은 로컬 우회를 사용하지 않는다.

## 변경 내용

- 관리자·랩 게이트와 D-085 기능 게이트에 loopback 전용 로컬 관리자 판정을 연결했다.
- 제품 구독 게이트와 AI 사용량 게이트도 같은 판정을 사용한다.
- 플랫폼 DB가 없는 worktree에서도 `/api/auth/status`가 로컬 접근 상태를 읽기 전용으로 알려 주도록 fallback을 추가했다.
- 로컬 서버 시작 로그에 경고를 남긴다.
- `start-built.ps1`가 두 환경변수를 API 프로세스에만 전달하고, 이전 API의 오래된 상태 응답도 안전하게 처리하도록 했다.
- `tasks/LOCAL-REVIEW/로컬확인방법.md`를 추가했다.

운영 `.env`, 배포 설정, 운영 DB에는 쓰지 않았다. 로컬 DB에도 넣은 행은 없다.

## 검증

- 관련 테스트: **60 passed**
- PowerShell launcher parse errors: 0
- `git diff --check`: 통과
- 독립 검수: 2안 안전성 관련 최종 findings 없음
- 실제 로컬 API:
  - `/health`: 200
  - `/api/auth/status`: `local_dev_access=true`
  - `/api/features`: 관리자 전용 기능 목록 반환
  - `/api/admin/ai-usage/accounts`: 200
- 실제 프런트 HTTP 확인: 토지 5173, 복합 5174, 집합 5175, 지역프로필 5177, 임대 5178, 관리자 5179, Insight 5180 모두 200.

## 화면 확인

- 토지: `http://localhost:5173/land/` 로드 및 토지 분석 안내 모달 확인. 회귀 기능은 관리자 게이트가 열린 상태까지 확인했다.
- 복합: `http://localhost:5174/built/` 로드. 회귀 변수·분석 표본 영역과 AI 어시스턴트 버튼이 표시됐다.
- 집합: `http://localhost:5175/collective/` 로드 확인.
- 임대: `http://localhost:5178/rent/` 로드 확인.
- 관리자: `http://localhost:5179/lab/` 로드. 관리자 카드와 비공개 표시를 확인했다.
- AI 패널: 복합 화면에 진입 버튼 표시 확인. AI 요청은 외부 API 키 설정 여부에 따라 템플릿 모드일 수 있다.

## T가 지금 볼 수 있는 상태

현재 로컬 검수 서버가 실행 중이다.

- backend: `http://127.0.0.1:8000`
- frontend 주소는 `tasks/LOCAL-REVIEW/로컬확인방법.md`에 정리했다.
- 수정 worktree: `D:\ch2\_agent_tmp\local-review\macro`
- 브랜치: `cursor/local-review`

## 커밋·push

결과 문서와 코드는 이 worktree에서 커밋한 뒤 `fetch → rebase → origin/main push`한다. 공용 본체 로컬 main에는 병합하지 않는다.
