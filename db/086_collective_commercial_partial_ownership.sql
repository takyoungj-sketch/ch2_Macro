-- IMP-032 (D-049 와 같은 규칙): 집합상가·집합공장 원장에 지분 표시를 넣고, 도로명 없는 거래를 cluster 없이 담는다.
-- 여러 번 실행해도 같다. 이 브랜치 코드(live_domains, import_refined)와 같은 배포에서 적용한다.
-- 적용: psql "$COLLECTIVE_DATABASE_URL" -f db/086_collective_commercial_partial_ownership.sql

ALTER TABLE collective_commercial_transactions
    ADD COLUMN IF NOT EXISTS is_partial_ownership BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE collective_commercial_transactions
    ADD COLUMN IF NOT EXISTS partial_ownership_label VARCHAR(32);

COMMENT ON COLUMN collective_commercial_transactions.is_partial_ownership IS
    'MOLIT 지분구분에 지분 포함. 원장·목록·건수·금액에는 넣고 단가·회귀에서는 뺀다 (D-049·IMP-032)';
COMMENT ON COLUMN collective_commercial_transactions.partial_ownership_label IS
    'MOLIT 지분구분 원문 (지분)';

CREATE INDEX IF NOT EXISTS ix_cc_tx_partial
    ON collective_commercial_transactions (is_partial_ownership)
    WHERE is_partial_ownership;

-- 도로명 없는 거래는 cluster 를 만들지 않는다. FK 는 남긴다(NULL 은 검사하지 않음).
ALTER TABLE collective_commercial_transactions
    ALTER COLUMN cluster_id DROP NOT NULL;

ALTER TABLE collective_commercial_transactions
    ALTER COLUMN cluster_key DROP NOT NULL;

-- deal_type 은 운영·로컬에는 있으나 db/ 에 DDL 이 없었다(로컬 information_schema: varchar(20), NULL 허용).
ALTER TABLE collective_commercial_transactions
    ADD COLUMN IF NOT EXISTS deal_type VARCHAR(20);
