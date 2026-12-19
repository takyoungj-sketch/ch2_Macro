from datetime import date, datetime
from pathlib import Path
from typing import Literal, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# uvicorn 실행 CWD 가 backend 가 아니어도 backend/.env 를 읽도록 고정
_BACKEND_DIR = Path(__file__).resolve().parent.parent
_ENV_FILE = _BACKEND_DIR / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )
    database_url: str = "postgresql+psycopg2://postgres:password@localhost:5432/land_stats"
    #: built_stats (복합부동산 연구 MVP). 비어 있으면 /api/built 라우터 미등록.
    built_database_url: str = Field(
        default="",
        validation_alias="BUILT_DATABASE_URL",
    )
    #: collective_stats (집합부동산 MVP). 비어 있으면 /api/collective 라우터 미등록.
    collective_database_url: str = Field(
        default="",
        validation_alias="COLLECTIVE_DATABASE_URL",
    )
    #: 로컬 대장DB parcel_master. 비어 있으면 collective URL의 형제 DB명을 시도.
    #: 없거나 연결 실패면 관리자 대장 조회는 503. VPS에 올리지 않는다.
    parcel_master_database_url: str = Field(
        default="",
        validation_alias="PARCEL_MASTER_DATABASE_URL",
    )
    #: rent_stats (주거 전월세 원장). 비어 있으면 임대 라우터 미등록(후속).
    rent_database_url: str = Field(
        default="",
        validation_alias="RENT_DATABASE_URL",
    )
    #: G3·Insight 전국 월 마트 (원장과 분리). 비어 있으면 land_stats 형제 macro_ts_stats 시도.
    macro_ts_database_url: str = Field(
        default="",
        validation_alias="MACRO_TS_DATABASE_URL",
    )
    secret_key: str = "change_me"
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    #: FN-008: 일반 사용자 앱 로그인만 임시 7일. 관리자·웹은 기존 수명 유지.
    fieldnote_app_token_expire_days: int = Field(default=7, gt=0, validation_alias="FIELDNOTE_APP_TOKEN_EXPIRE_DAYS")
    fieldnote_app_min_version_code: int = Field(default=0, ge=0, validation_alias="FIELDNOTE_APP_MIN_VERSION_CODE")
    fieldnote_app_latest_version_code: int = Field(default=0, ge=0, validation_alias="FIELDNOTE_APP_LATEST_VERSION_CODE")
    fieldnote_app_update_message: str = Field(default="", validation_alias="FIELDNOTE_APP_UPDATE_MESSAGE")
    fieldnote_app_blocked_features: str = Field(default="", validation_alias="FIELDNOTE_APP_BLOCKED_FEATURES")
    cors_origins: str = "http://localhost:5173,http://localhost:5174,http://localhost:5175,http://localhost:5176,http://localhost:5177,http://localhost:5178,http://127.0.0.1:5173,http://127.0.0.1:5176,http://127.0.0.1:5177,http://127.0.0.1:5178"
    #: 필터 분석 percentile 정렬용 work_mem(MB). 너무 작으면 디스크 스필로 매우 느려질 수 있음.
    paid_analyze_work_mem_mb: int = 192

    #: DECISIONS D-007 — 비어 있으면 인증 미들웨어 비활성. 값이 있으면 비-/health 요청은
    #: `X-Api-Token: <값>` 헤더가 필요하다. 결제·로그인 도입 전 1단 보호용.
    api_token: str = ""
    #: 명시적인 로컬 개발 접근. 운영 기본값은 비활성입니다.
    local_dev_access: bool = Field(default=False, validation_alias="CH2_LOCAL_DEV_ACCESS")
    #: 로컬 개발 접근은 deploy 환경도 명시적으로 local이어야만 유효하다.
    deploy_env: str = Field(default="production", validation_alias="CH2_DEPLOY_ENV")
    #: D-085 관리자 전용 기능 스위치(public|admin|off). 비우면 feature_gates 기본값(admin).
    #: backend/.env 로도 줄 수 있다(운영 서비스는 pydantic 이 .env 를 읽는다). 프로세스 환경변수가 우선.
    feature_rent_regression: str = Field(default="", validation_alias="FEATURE_RENT_REGRESSION")
    feature_land_regression: str = Field(default="", validation_alias="FEATURE_LAND_REGRESSION")
    feature_land_ledger_link: str = Field(default="", validation_alias="FEATURE_LAND_LEDGER_LINK")
    feature_collective_next: str = Field(default="", validation_alias="FEATURE_COLLECTIVE_NEXT")
    feature_ai2_screen: str = Field(default="", validation_alias="FEATURE_AI2_SCREEN")
    feature_profile_city: str = Field(default="", validation_alias="FEATURE_PROFILE_CITY")
    #: 관리자 API(`/api/admin/*`, `/api/lab/*`)의 대체 인증 토큰.
    #: 관리자 세션이 없을 때 `X-Qa-Audit-Token` 이 이 값과 같아야 한다. 비어 있으면 토큰 경로는 거부.
    qa_audit_token: str = Field(default="", validation_alias="QA_AUDIT_TOKEN")

    #: V2 API 운영 고정 기준월. None 이면 최신 완료 집계월을 사용한다.
    stats_v2_default_as_of_month: Optional[date] = Field(
        default=None,
        validation_alias="STATS_V2_DEFAULT_AS_OF_MONTH",
        description="고정 시 우선. 미설정 시 최신 완료 집계월",
    )
    #: 로컬·검증: «오늘» 대신 이 날짜로 직전 달 as_of_month 를 계산. 예: 2026-01-01 → 2025-12-01.
    #: stats_v2_default_as_of_month 가 있으면 그쪽이 우선(이 필드는 무시).
    stats_v2_assumed_today: Optional[date] = Field(
        default=None,
        validation_alias="STATS_V2_ASSUMED_TODAY",
        description="통계 기준일 가정(STATS_V2_ASSUMED_TODAY)",
    )

    #: CH2 AI — OpenAI (비어 있으면 템플릿·Explain presets 모드)
    openai_api_key: str = Field(default="", validation_alias="OPENAI_API_KEY")
    openai_model: str = Field(default="gpt-5-mini", validation_alias="OPENAI_MODEL")
    ai_session_ttl_seconds: int = Field(default=86400, validation_alias="AI_SESSION_TTL_SECONDS")
    ai_rate_limit_per_minute: int = Field(default=30, validation_alias="AI_RATE_LIMIT_PER_MINUTE")
    #: CH2 AI — 템플릿 내러티브 OpenAI polish (OPENAI_API_KEY 필요)
    ai_polish_enabled: bool = Field(default=False, validation_alias="AI_POLISH_ENABLED")
    #: 실험 — 일상 대화 톤·인사 허용 (사실·수치는 CH2 지식·Bundle만)
    ai_casual_dialogue_enabled: bool = Field(
        default=True,
        validation_alias="AI_CASUAL_DIALOGUE_ENABLED",
    )
    #: 개발·검증 — 라우팅/템플릿 우회, LLM 우선 (화면 facts는 soft cite만)
    ai_open_mode: bool = Field(
        default=False,
        validation_alias="AI_OPEN_MODE",
    )
    #: 실험 — 서버 전체 월 LLM 호출 상한. 0이면 횟수 한도 없음.
    ai_monthly_call_limit: int = Field(default=200, validation_alias="AI_MONTHLY_CALL_LIMIT")
    #: 실험 — 서버 전체 월 추정 원 상한. 0이면 비용 한도 없음.
    ai_monthly_budget_krw: float = Field(default=10000, validation_alias="AI_MONTHLY_BUDGET_KRW")
    ai_usd_krw: float = Field(default=1400, validation_alias="AI_USD_KRW")
    ai_usage_log_dir: str = Field(default="", validation_alias="AI_USAGE_LOG_DIR")
    #: 집합 1단계 C-05 — 미지원 파라미터 경고·집계 모드(이름만 기록, 거절 없음).
    api_param_warn_enabled: bool = Field(default=True, validation_alias="API_PARAM_WARN_ENABLED")
    #: JSONL 경로. 상대 경로는 저장소 루트 기준. 운영 경로는 배포 때 정한다.
    api_param_warn_path: str = Field(default="logs/api_param_warn.jsonl", validation_alias="API_PARAM_WARN_PATH")
    api_param_warn_flush_seconds: int = Field(default=3600, validation_alias="API_PARAM_WARN_FLUSH_SECONDS")
    #: Enable only after db/077_platform_ai_allowances.sql and client rollout.
    ai_subscription_quota_enabled: bool = Field(default=False, validation_alias="AI_SUBSCRIPTION_QUOTA_ENABLED")
    ai_max_output_tokens: int = Field(default=8000, ge=512, le=16000, validation_alias="AI_MAX_OUTPUT_TOKENS")
    #: gpt-5·o 계열 추론 강도(minimal|low|medium|high). 비우면 모델 기본값(medium).
    ai_reasoning_effort: str = Field(default="low", validation_alias="AI_REASONING_EFFORT")
    #: 비어 있으면 OPENAI_MODEL / AI_REASONING_EFFORT 를 쓴다. 기본 모델은 여기서 바꾸지 않는다.
    openai_model_macro_chat: str = Field(default="", validation_alias="OPENAI_MODEL_MACRO_CHAT")
    openai_model_macro_explain: str = Field(default="", validation_alias="OPENAI_MODEL_MACRO_EXPLAIN")
    openai_model_fieldnote_vision: str = Field(default="", validation_alias="OPENAI_MODEL_FIELDNOTE_VISION")
    ai_reasoning_effort_macro_chat: str = Field(default="", validation_alias="AI_REASONING_EFFORT_MACRO_CHAT")
    ai_reasoning_effort_macro_explain: str = Field(default="", validation_alias="AI_REASONING_EFFORT_MACRO_EXPLAIN")
    ai_reasoning_effort_fieldnote_vision: str = Field(default="", validation_alias="AI_REASONING_EFFORT_FIELDNOTE_VISION")
    ai_model_caps_override: str = Field(default="", validation_alias="AI_MODEL_CAPS_OVERRIDE")
    ai_model_prices_override: str = Field(default="", validation_alias="AI_MODEL_PRICES_OVERRIDE")
    ai_paid_emergency_stop: bool = Field(default=False, validation_alias="AI_PAID_EMERGENCY_STOP")
    #: AI2 프로토콜 랩(`/api/lab/ai2/*`). 운영 기본 비활성. 켜도 관리자 전용.
    ai2_lab_enabled: bool = Field(default=False, validation_alias="AI2_LAB_ENABLED")
    #: AI 요청 제한에서 X-Real-IP 를 믿을 직접 접속 주소(쉼표 구분). nginx 가 같은 호스트일 때 loopback.
    ai_trusted_proxies: str = Field(default="127.0.0.1,::1", validation_alias="AI_TRUSTED_PROXIES")
    #: CH2 AI — Tavily 웹 검색 (없으면 DuckDuckGo Instant 폴백)
    tavily_api_key: str = Field(default="", validation_alias="TAVILY_API_KEY")
    #: 카카오 Local API (FieldNote 주소 지오코딩 프록시)
    kakao_rest_api_key: str = Field(default="", validation_alias="KAKAO_REST_API_KEY")
    #: VWorld 2D API (Map Hub 타일·행정경계 Data API)
    vworld_api_key: str = Field(default="", validation_alias="VWORLD_API_KEY")
    vworld_api_domain: str = Field(default="localhost", validation_alias="VWORLD_API_DOMAIN")

    #: ch2_platform — 통합 회원·게시판·구독 (Macro 통계 DB와 분리)
    platform_database_url: str = Field(default="", validation_alias="DATABASE_URL_PLATFORM")
    platform_ro_database_url: str = Field(default="", validation_alias="DATABASE_URL_PLATFORM_RO")
    google_client_id: str = Field(default="", validation_alias="GOOGLE_CLIENT_ID")
    google_client_secret: str = Field(default="", validation_alias="GOOGLE_CLIENT_SECRET")
    google_oauth_redirect_uri: str = Field(
        default="https://ch2data.com/api/auth/google/callback",
        validation_alias="GOOGLE_OAUTH_REDIRECT_URI",
    )
    #: 카카오 로그인 (지오코딩 KAKAO_REST_API_KEY와 별도. REST 키와 값이 같아도 됨)
    kakao_client_id: str = Field(default="", validation_alias="KAKAO_CLIENT_ID")
    kakao_client_secret: str = Field(default="", validation_alias="KAKAO_CLIENT_SECRET")
    kakao_oauth_redirect_uri: str = Field(
        default="https://ch2data.com/api/auth/kakao/callback",
        validation_alias="KAKAO_OAUTH_REDIRECT_URI",
    )
    platform_cookie_domain: str = Field(default=".ch2data.com", validation_alias="PLATFORM_COOKIE_DOMAIN")
    platform_cookie_secure: bool = Field(default=True, validation_alias="PLATFORM_COOKIE_SECURE")
    #: 고객의 소리 관리자 비밀번호 로그인. 비어 있으면 비활성. git에 값을 넣지 말 것.
    platform_staff_password: str = Field(default="", validation_alias="PLATFORM_STAFF_PASSWORD")
    #: 토스 심사용 이메일·비밀번호 로그인. 비어 있으면 비활성. git에 값을 넣지 말 것.
    platform_review_email: str = Field(default="", validation_alias="PLATFORM_REVIEW_EMAIL")
    platform_review_password: str = Field(default="", validation_alias="PLATFORM_REVIEW_PASSWORD")
    fieldnote_ai_monthly_quota: int = Field(default=50, validation_alias="FIELDNOTE_AI_MONTHLY_QUOTA")
    #: 단문/장문/주소표 분리 한도 (클라와 맞춤). legacy fieldnote_ai_monthly_quota는 하위호환용.
    fieldnote_ai_short_monthly_quota: int = Field(
        default=100, validation_alias="FIELDNOTE_AI_SHORT_MONTHLY_QUOTA"
    )
    fieldnote_ai_long_monthly_quota: int = Field(
        default=50, validation_alias="FIELDNOTE_AI_LONG_MONTHLY_QUOTA"
    )
    fieldnote_ai_sheet_monthly_quota: int = Field(
        default=40, validation_alias="FIELDNOTE_AI_SHEET_MONTHLY_QUOTA"
    )
    fieldnote_ai_short_pro_monthly_quota: int = Field(
        default=500, validation_alias="FIELDNOTE_AI_SHORT_PRO_MONTHLY_QUOTA"
    )
    fieldnote_ai_long_pro_monthly_quota: int = Field(
        default=250, validation_alias="FIELDNOTE_AI_LONG_PRO_MONTHLY_QUOTA"
    )
    fieldnote_ai_sheet_pro_monthly_quota: int = Field(
        default=200, validation_alias="FIELDNOTE_AI_SHEET_PRO_MONTHLY_QUOTA"
    )
    #: FN-001. 비로그인은 이 값이 0이면 거절한다. 기기 ID 한도로 되돌리지 않는다.
    fieldnote_ai_anon_monthly_quota: int = Field(
        default=0, validation_alias="FIELDNOTE_AI_ANON_MONTHLY_QUOTA"
    )
    fieldnote_ai_paid_monthly_photo: int = Field(default=500, validation_alias="FIELDNOTE_AI_PAID_MONTHLY_PHOTO")
    fieldnote_ai_paid_monthly_sheet: int = Field(default=100, validation_alias="FIELDNOTE_AI_PAID_MONTHLY_SHEET")
    fieldnote_ai_paid_monthly_write: int = Field(default=100, validation_alias="FIELDNOTE_AI_PAID_MONTHLY_WRITE")
    fieldnote_ai_trial_monthly_photo: int = Field(default=125, validation_alias="FIELDNOTE_AI_TRIAL_MONTHLY_PHOTO")
    fieldnote_ai_trial_monthly_sheet: int = Field(default=25, validation_alias="FIELDNOTE_AI_TRIAL_MONTHLY_SHEET")
    fieldnote_ai_trial_monthly_write: int = Field(default=25, validation_alias="FIELDNOTE_AI_TRIAL_MONTHLY_WRITE")
    fieldnote_ai_admin_monthly_photo: int = Field(default=1000, validation_alias="FIELDNOTE_AI_ADMIN_MONTHLY_PHOTO")
    fieldnote_ai_admin_monthly_sheet: int = Field(default=200, validation_alias="FIELDNOTE_AI_ADMIN_MONTHLY_SHEET")
    fieldnote_ai_admin_monthly_write: int = Field(default=200, validation_alias="FIELDNOTE_AI_ADMIN_MONTHLY_WRITE")
    fieldnote_ai_daily_cap_calls: int = Field(default=300, validation_alias="FIELDNOTE_AI_DAILY_CAP_CALLS")
    fieldnote_ai_daily_cap_usd: float = Field(default=5.0, validation_alias="FIELDNOTE_AI_DAILY_CAP_USD")
    fieldnote_ai_worst_call_usd: float = Field(default=0.025, validation_alias="FIELDNOTE_AI_WORST_CALL_USD")
    fieldnote_ai_account_per_minute: int = Field(default=10, validation_alias="FIELDNOTE_AI_ACCOUNT_PER_MINUTE")
    fieldnote_ai_account_per_hour: int = Field(default=120, validation_alias="FIELDNOTE_AI_ACCOUNT_PER_HOUR")
    fieldnote_ai_ip_per_minute: int = Field(default=20, validation_alias="FIELDNOTE_AI_IP_PER_MINUTE")
    fieldnote_ai_ip_per_hour: int = Field(default=240, validation_alias="FIELDNOTE_AI_IP_PER_HOUR")
    fieldnote_ai_accept_legacy_format: bool = Field(
        default=True, validation_alias="FIELDNOTE_AI_ACCEPT_LEGACY_FORMAT"
    )
    #: 토스페이먼츠 (Macro 웹). 비어 있으면 /subscribe 결제는 비활성.
    toss_client_key: str = Field(default="", validation_alias="TOSS_CLIENT_KEY")
    toss_secret_key: str = Field(default="", validation_alias="TOSS_SECRET_KEY")
    toss_webhook_secret: str = Field(default="", validation_alias="TOSS_WEBHOOK_SECRET")
    #: True 이면 Play purchase_token 을 Google API 없이 entitlement 부여 (로컬 테스트 전용)
    play_billing_allow_stub: bool = Field(default=False, validation_alias="PLAY_BILLING_ALLOW_STUB")
    ch2_policy_start: Optional[datetime] = Field(default=None, validation_alias="CH2_POLICY_START")
    ch2_entitlement_mode: Literal["legacy", "v2"] = Field(default="legacy", validation_alias="CH2_ENTITLEMENT_MODE")
    ch2_deploy_env: Literal["production", "local", "test"] = Field(default="production", validation_alias="CH2_DEPLOY_ENV")
    ch2_billing_paused: bool = Field(default=False, validation_alias="CH2_BILLING_PAUSED")
    ch2_billing_resumed_at: str = Field(default="", validation_alias="CH2_BILLING_RESUMED_AT")

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",")]


settings = Settings()
