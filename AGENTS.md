## 삭제·파일 안전 규칙 (INC-1130, 필수)

1. 삭제 명령(Remove-Item, rm, del, rmdir, rd, git clean, git reset --hard, Format-*)은 절대 자동 실행하지 말고 반드시 승인 화면으로 올린다.
2. PowerShell 자동 변수($home, $HOME, $PWD, $PSHOME, $Host, $_, $input, $args, $env:USERPROFILE)에 값을 대입하지 않는다. 임시 경로 변수는 $tmpDir처럼 새 이름을 쓴다.
3. PowerShell 스크립트·한 줄 명령 맨 앞에 Set-StrictMode -Version Latest; $ErrorActionPreference = 'Stop' 를 둔다.
4. 지우기 전에 대상 경로를 Resolve-Path로 풀어 화면에 출력하고, D:\ch2\_agent_tmp\<창이름>\ 안일 때만 지운다. 아니면 멈추고 T에게 묻는다.
5. 경로 변수가 비었거나($null, '') 드라이브 루트·사용자 폴더(C:\Users\J)·저장소 루트이면 어떤 쓰기·삭제도 하지 않는다.
6. 보호 대상은 절대 지우거나 옮기거나 권한을 바꾸지 않는다: C:\Users\J 전체, D:\CH2_backup·G:\CH2_backup 전체(keys, platform, 대장 백업, deletion_ledger 포함), D:\ch2\필드노트 키스토어, 배포 .pem, %APPDATA%\postgresql, E:\ 원천 CSV·파일 히스토리.
7. 관리자 권한(Start-Process -Verb RunAs, sudo, 관리자 셸)을 쓰지 않는다. 필요하면 멈추고 T에게 요청한다.
8. -Recurse -Force 조합은 _agent_tmp 안이 아니면 쓰지 않는다. 여러 파일을 지울 땐 먼저 -WhatIf로 목록을 보고한다.
9. icacls·takeown·Set-Acl로 보관 폴더·키 파일의 삭제 거부 권한을 풀거나 바꾸지 않는다. 푸는 건 T만 한다. 거부 때문에 명령이 실패하면(종료 코드 0이어도 파일이 남아 있으면) 우회하지 말고 멈춘다.
10. 실수로 지우거나 덮어썼다면 즉시 작업을 멈추고, 더 고치려 하지 말고 무엇을 했는지 그대로 T와 총괄에게 보고한다.

> 예외: 공용 저장소의 `python scripts\ingest_opus.py` 실행은 허용한다. 이 스크립트가 끝날 때 자기가 만든 `.git/ingest_opus.lock`을 지우는 것과 받은편지함 원본을 push 성공 뒤 `ops-inbox\_done\`으로 옮기는 것은 자동 삭제 금지 대상이 아니다. Git의 `index.lock`이나 다른 잠금 파일은 지우지 않는다(근거 `tasks/OPS-019/RESULT.md`).

# CH2 Macro — Cursor Agent 지침

전역 Git·버전 정책: `~/.cursor/agent.md`  
전체 협업 규칙은 `D:\ch2\CH2_SHARED_OPS\RULES.md`를 따른다.  
**제품 헌법:** [`docs/CH2_CONSTITUTION.md`](docs/CH2_CONSTITUTION.md) · 설명: [`docs/CH2_EXPLAIN_CONSTITUTION.md`](docs/CH2_EXPLAIN_CONSTITUTION.md) · AI: [`docs/CH2_AI_CONSTITUTION.md`](docs/CH2_AI_CONSTITUTION.md)

---

## 안전·역할 규칙 (항상 — 상세 [`.cursor/rules/ch2-safety.mdc`](.cursor/rules/ch2-safety.mdc))

- **최종 결정은 T.** 개발 에이전트는 지시 범위만, 자기 worktree·브랜치에서. 범위 밖 발견은 메모로 보고.
- **main 병합·통합 테스트·운영 배포는 Cursor가 맡는다. T 승인 뒤에만.** Codex는 승인 없이 main에 병합하거나 운영 배포하지 않는다. 지시에 「push 없음」이면 push 하지 않는다. 아래 배포 절차는 T의 배포 승인이 있을 때 Cursor가 쓴다.
- **운영 DB 쓰기 금지.** 로컬 부동산 DB 조회·검증은 `service=ch2_ro`로 하며, 이미 합의된 지시서 범위 안에서는 단계마다 승인을 다시 요구하지 않는다. 진짜 로컬 DB 쓰기는 런북의 `--real-apply`(5조건, `ops_guards`)로 T 지시가 있을 때만. 리허설 쓰기는 `*_p2r` 에만.
- 로컬 개발 `.env`는 에이전트·프로그램이 읽어 써도 된다. 값·비밀번호·토큰·접속 문자열 전체는 채팅·보고서·로그·Git에 출력·커밋하지 않는다. 운영 서버·운영 DB·결제 비밀키·서명키·AWS는 기존처럼 지시된 작업에서만 쓴다. 지번·주소·좌표가 든 산출물은 `logs/`(gitignore)에만, **`logs/` 커밋 금지.**
- 운영 서버 ssh·scp·rsync와 운영 배포 스크립트는 총괄 지시서에 서버 작업이 적힌 경우에만 쓴다. 개선창 작업은 운영 서버에 접속하지 않는다.
- Cursor 자동 실행은 ssh를 막지 않으므로, 실행 금지 스크립트(`deploy-hub.sh` 등)는 서버 쪽 잠금으로 막는다. 그 잠금은 PAY-003-A 서버 배치 때 적용한다.
- 원천 `raw/` 정션은 필요할 때만 만들고 `rmdir` 로 해제(원본 4,176파일 확인).
- 단계 실패 → 그 자리에서 멈추고 보고. 「검증 못 함」은 통과가 아니다.
- 인계 상태: [`docs/ops/HANDOFF_CURSOR_20261116.md`](docs/ops/HANDOFF_CURSOR_20261116.md)

---

## 배포 (사용자가 「배포」「웹 반영」「VPS」 요청 시 — Cursor, T 승인 뒤)

**추가 확인 없이** [deploy/AGENT_DEPLOY_RUNBOOK.md](deploy/AGENT_DEPLOY_RUNBOOK.md) 전체를 따른다.

요약:

1. commit → `git push origin main`
2. `deploy/scripts/deploy-from-windows.ps1 -Scope <built|land|collective|insight|all>`
3. 운영 URL 스모크 검증 후 보고

고정값: SSH 키 `LightsailDefaultKey-ap-northeast-2.pem`(repo 루트), VPS `ubuntu@13.209.203.178`, 경로 `/opt/ch2_Macro`.

**T의 배포 승인이 있을 때 Cursor가 배포 절차에 따라 push한다** (전역 agent.md §6 예외). 다른 실행 AI는 배포 요청을 받으면 Cursor에 넘긴다.

---

## 로컬 dev URL

| 앱 | URL |
|----|-----|
| 복합 | http://localhost:5174/built/ |
| 토지 | http://localhost:5173/land/ |
| 토지 재구축 | http://localhost:5176/land/ → API `:8001` (`land_stats_next`) |
| 집합 | http://localhost:5175/collective/ |
| 임대 | http://localhost:5178/rent/ · 전환율 실험 종료 [`docs/RENT_CONVERSION_EXPERIMENT.md`](docs/RENT_CONVERSION_EXPERIMENT.md) |
| Macro Insight | http://localhost:5180/insight/ · FAQ [`docs/MACRO_INSIGHT_PLAN.md`](docs/MACRO_INSIGHT_PLAN.md) |
| 관리자 | http://localhost:5179/lab/ · 계획일지·검증로봇·Twin·전환율 [`docs/CH2_LAB_HUB.md`](docs/CH2_LAB_HUB.md) · 정리 규칙 [`.cursor/rules/lab-plan-log.mdc`](.cursor/rules/lab-plan-log.mdc) |
| API | http://127.0.0.1:8000 |
| AI | http://127.0.0.1:8000/api/ai/health · 헌법 [`CH2_CONSTITUTION.md`](docs/CH2_CONSTITUTION.md) · 설명 [`CH2_EXPLAIN_CONSTITUTION.md`](docs/CH2_EXPLAIN_CONSTITUTION.md) · AI [`CH2_AI_CONSTITUTION.md`](docs/CH2_AI_CONSTITUTION.md) |

---

## 토지 원장 조회 성능 (재발 금지)

기본통계·매트릭스 모달이 다시 수 초~수십 초로 느려지지 않게:

- **SSOT:** [`docs/LAND_LEDGER_QUERY_PERF.md`](docs/LAND_LEDGER_QUERY_PERF.md)
- **헬퍼:** `backend/app/ledger_region_sql.py` (`=` / expanding `IN`, `ANY` 금지)
- **규칙:** `.cursor/rules/land-ledger-query-perf.mdc`

원장 핫패스에 `beopjungri_code = ANY` 또는 롤링 버킷마다 DB 재조회를 넣지 말 것.

---

## 커밋

- 사용자가 배포만 요청: 변경 범위에 맞는 파일만 commit (전체 `git add .` 지양).
- `.env`, `*.pem`, 대용량 원본 커밋 금지.
- 에이전트가 만든 커밋에는 `Co-Authored-By:` 줄로 작성 에이전트를 밝힌다.

---

## 작업 폴더 (에이전트 여럿이 같은 저장소를 쓸 때)

- 에이전트마다 별도 worktree를 쓴다. 예: `git worktree add ../ch2_Macro-<작업명> origin/main -b <브랜치>`.
- 작업 시작 전에 반드시 `git fetch && git log HEAD..origin/main` 으로 최신 상태를 확인한다. 뒤처져 있으면 최신 main 에서 다시 시작한다.
- 원래 폴더 `D:/ch2/ch2_Macro` 에 커밋하지 않은 변경을 남기지 않는다.

---

## 집합(주거·비주거) 쌍 작업

주거용·비주거용 집합은 **분석 단위만 다름**(건물/단지 vs 도로명 cluster). **통계 방식·UI·UX는 동일**하게 유지한다.

집합 관련 작업 시 **기본으로 주거 + 비주거를 동시에** 수정한다. 상세: `.cursor/rules/collective-residential-commercial-parity.mdc`

---

## 5앱 형식 패리티

탭 글자·필터 UX·모달 크롬처럼 **형식이면** 토지·복합·집합·임대·지역프로필에 **같이** 적용한다. 랩 제외. 상세: `.cursor/rules/five-app-format-parity.mdc` · 결정 D-072
