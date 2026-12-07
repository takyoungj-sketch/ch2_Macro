-- 085: 결제 거래 원장(PAY-P3). 대상 DB: ch2_platform. 더하기만 한다. 두 번 돌려도 안전하다.
-- 앱 역할(DATABASE_URL_PLATFORM의 사용자)로 적용한다. 다른 역할이 만들면 백엔드가 원장에 쓰지 못한다.
BEGIN;

-- users·subscriptions와 외래키를 두지 않는다. 회원을 지워도 거래 기록은 남아야 한다.
-- 이메일·토스 고객키·빌링키·카드 정보 열은 두지 않는다.
CREATE TABLE IF NOT EXISTS payment_ledger (
    id BIGSERIAL PRIMARY KEY,
    -- 최초 거래: 한 번 적으면 고치지 않는다 (period_*는 승인 때 한 번 채운다)
    order_id VARCHAR(255) NOT NULL UNIQUE,
    user_id BIGINT NOT NULL,
    subscription_id BIGINT NOT NULL,
    plan_id VARCHAR(64) NOT NULL,
    amount_krw INTEGER NOT NULL,
    currency VARCHAR(3) NOT NULL DEFAULT 'KRW',
    kind VARCHAR(16) NOT NULL,
    attempted_at TIMESTAMPTZ NOT NULL,
    period_start TIMESTAMPTZ,
    period_end TIMESTAMPTZ,
    consent_at TIMESTAMPTZ,
    terms_version VARCHAR(32),
    -- 현재 상태
    status VARCHAR(24) NOT NULL,
    toss_payment_key VARCHAR(200),
    approved_at TIMESTAMPTZ,
    failed_code VARCHAR(80),
    cancel_total_krw INTEGER NOT NULL DEFAULT 0,
    last_checked_at TIMESTAMPTZ,
    review_needed BOOLEAN NOT NULL DEFAULT FALSE,
    -- 변경 이력: 덧붙이기만 한다
    history JSONB NOT NULL DEFAULT '[]'::jsonb,
    -- 보관: 미확정은 비워 둔다 (해결 전에 지우지 않는다)
    retain_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT payment_ledger_status_chk CHECK (
        status IN ('attempted', 'approved', 'declined', 'unknown', 'void', 'canceled', 'partial_canceled')
    )
);

CREATE INDEX IF NOT EXISTS idx_payment_ledger_user ON payment_ledger (user_id);
CREATE INDEX IF NOT EXISTS idx_payment_ledger_status ON payment_ledger (status);

-- 값은 다음 단계에서 채운다.
ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS autopay_consent_at TIMESTAMPTZ;
ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS autopay_terms_version VARCHAR(32);

CREATE UNIQUE INDEX IF NOT EXISTS uq_subscriptions_web_toss_active
    ON subscriptions (user_id) WHERE source = 'web_toss' AND status = 'active';

COMMIT;
