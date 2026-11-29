"""로컬 읽기 전용 역할 ch2_ro 권한을 부동산 DB에 다시 부여한다.

새 스키마나 이름 규칙에 맞는 새 DB가 생기면 이 스크립트를 다시 실행한다.
파이프라인 코드는 바꾸지 않는다. 비밀번호와 접속 문자열은 출력하지 않는다.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import secrets
import sys
from urllib.parse import unquote, urlparse

import psycopg2
from psycopg2 import sql

ROLE = "ch2_ro"
EXCLUDED = {"ch2_platform", "postgres"}
PREFIXES = ("land_", "built_", "collective_", "rent_", "parcel_", "prodonly_")
SELFTEST_DB = "ch2_ro_selftest"
CANONICAL_ENV = Path(r"D:\ch2\ch2_Macro\backend\.env")


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def env_file() -> Path:
    local = repo_root() / "backend" / ".env"
    if local.is_file():
        return local
    if CANONICAL_ENV.is_file():
        return CANONICAL_ENV
    raise SystemExit("backend/.env 없음")


def postgres_parts() -> dict[str, str]:
    url = ""
    for raw in env_file().read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() == "DATABASE_URL":
            url = value.strip().strip('"').strip("'")
            break
    if url.startswith("postgresql+psycopg2://"):
        url = "postgresql://" + url[len("postgresql+psycopg2://") :]
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if host not in {"localhost", "127.0.0.1", "::1"}:
        raise SystemExit("로컬 루프백이 아니라 중단")
    return {
        "host": host,
        "port": str(parsed.port or 5432),
        "user": unquote(parsed.username or ""),
        "password": unquote(parsed.password or ""),
        "dbname": (parsed.path or "").lstrip("/") or "postgres",
    }


def connect(parts: dict[str, str], dbname: str):
    return psycopg2.connect(
        host=parts["host"],
        port=int(parts["port"]),
        user=parts["user"],
        password=parts["password"],
        dbname=dbname,
        connect_timeout=8,
    )


def is_target(name: str) -> bool:
    if name in EXCLUDED or name.startswith("template"):
        return False
    if any(name.startswith(prefix) for prefix in PREFIXES):
        return True
    return "_p2r" in name


def login_roles(conn) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT rolname FROM pg_roles
            WHERE rolcanlogin AND rolname NOT LIKE 'pg\\_%' ESCAPE '\\'
            ORDER BY rolname
            """
        )
        return [row[0] for row in cur.fetchall()]


def ensure_role(conn, password: str) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,))
        exists = cur.fetchone() is not None
        if not exists:
            cur.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION NOBYPASSRLS PASSWORD {}"
                ).format(sql.Identifier(ROLE), sql.Literal(password))
            )
        cur.execute(
            sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(sql.Identifier(ROLE))
        )
    conn.commit()
    return "created" if not exists else "exists"


def service_file() -> Path:
    # PostgreSQL 18 Windows per-user path is the dotted name.
    return Path(os.environ["APPDATA"]) / "postgresql" / ".pg_service.conf"


def ensure_service_file() -> None:
    service = service_file()
    service.parent.mkdir(parents=True, exist_ok=True)
    block = f"[{ROLE}]\nhost=localhost\nport=5432\nuser={ROLE}\ndbname=land_stats\n"
    text = service.read_text(encoding="utf-8") if service.is_file() else ""
    if f"[{ROLE}]" not in text:
        if text and not text.endswith("\n"):
            text += "\n"
        service.write_text(text + block, encoding="utf-8")


def write_pgpass(password: str) -> None:
    folder = Path(os.environ["APPDATA"]) / "postgresql"
    folder.mkdir(parents=True, exist_ok=True)
    pgpass = folder / "pgpass.conf"
    line = f"localhost:5432:*:{ROLE}:{password}"
    existing = pgpass.read_text(encoding="utf-8") if pgpass.is_file() else ""
    kept = [row for row in existing.splitlines() if f":{ROLE}:" not in row]
    kept.append(line)
    pgpass.write_text("\n".join(kept) + "\n", encoding="utf-8")


def grant_database(parts: dict[str, str], dbname: str) -> list[str]:
    admin = connect(parts, "postgres")
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(dbname), sql.Identifier(ROLE))
        )
    admin.close()
    conn = connect(parts, dbname)
    conn.autocommit = True
    schemas: list[str] = []
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT nspname FROM pg_namespace
            WHERE nspname NOT IN ('pg_catalog', 'information_schema')
              AND nspname NOT LIKE 'pg\\_%' ESCAPE '\\'
            ORDER BY nspname
            """
        )
        schemas = [row[0] for row in cur.fetchall()]
        for schema in schemas:
            ident = sql.Identifier(schema)
            cur.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(ident, sql.Identifier(ROLE)))
            cur.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(ident, sql.Identifier(ROLE)))
            cur.execute(
                sql.SQL("GRANT SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}").format(ident, sql.Identifier(ROLE))
            )
            cur.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA {} "
                    "GRANT SELECT ON TABLES TO {}"
                ).format(ident, sql.Identifier(ROLE))
            )
            cur.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA {} "
                    "GRANT SELECT ON SEQUENCES TO {}"
                ).format(ident, sql.Identifier(ROLE))
            )
    conn.close()
    return schemas


def revoke_platform_public(parts: dict[str, str]) -> None:
    conn = connect(parts, "postgres")
    conn.autocommit = True
    roles = login_roles(conn)
    allowed = {"postgres", ROLE}
    if any(role not in allowed for role in roles):
        conn.close()
        raise SystemExit("로그인 역할이 postgres와 ch2_ro 밖에도 있어 REVOKE를 중단")
    with conn.cursor() as cur:
        cur.execute("REVOKE CONNECT ON DATABASE ch2_platform FROM PUBLIC")
    conn.close()


def target_names(parts: dict[str, str], extra: list[str]) -> list[str]:
    conn = connect(parts, "postgres")
    with conn.cursor() as cur:
        cur.execute("SELECT datname FROM pg_database WHERE datallowconn ORDER BY datname")
        names = [row[0] for row in cur.fetchall()]
    conn.close()
    chosen = [name for name in names if is_target(name)]
    for name in extra:
        if name not in chosen:
            chosen.append(name)
    return chosen


def selftest(parts: dict[str, str]) -> None:
    admin = connect(parts, "postgres")
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (SELFTEST_DB,))
        if cur.fetchone():
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (SELFTEST_DB,),
            )
            cur.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(SELFTEST_DB)))
        cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(SELFTEST_DB)))
    admin.close()
    try:
        grant_database(parts, SELFTEST_DB)
        owner = connect(parts, SELFTEST_DB)
        owner.autocommit = True
        with owner.cursor() as cur:
            cur.execute("CREATE TABLE public.ch2_ro_probe (id integer)")
            cur.execute("INSERT INTO public.ch2_ro_probe (id) VALUES (1)")
        owner.close()
        reader = psycopg2.connect(f"service={ROLE} dbname={SELFTEST_DB}", connect_timeout=8)
        with reader.cursor() as cur:
            cur.execute("SELECT id FROM public.ch2_ro_probe")
            row = cur.fetchone()
        reader.close()
        if row != (1,):
            raise SystemExit("selftest select 결과 불일치")
        print("selftest select=ok")
    finally:
        admin = connect(parts, "postgres")
        admin.autocommit = True
        with admin.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (SELFTEST_DB,),
            )
            cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(SELFTEST_DB)))
        admin.close()
        print("selftest dropped")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ensure-role", action="store_true")
    parser.add_argument("--revoke-platform-public", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--also", action="append", default=[])
    args = parser.parse_args()
    parts = postgres_parts()
    if parts["user"] != "postgres":
        raise SystemExit("부여는 postgres 계정으로만")
    admin = connect(parts, "postgres")
    admin.autocommit = True
    if args.revoke_platform_public:
        roles = login_roles(admin)
        if any(role not in {"postgres", ROLE} for role in roles) or "postgres" not in roles:
            admin.close()
            raise SystemExit("로그인 역할이 postgres 외 다른 계정을 포함해 REVOKE를 중단")
    password = secrets.token_urlsafe(24)
    state = ensure_role(admin, password)
    admin.close()
    ensure_service_file()
    if state == "created":
        write_pgpass(password)
        print("role=created client_files=written")
    else:
        print("role=exists service_file=ensured")
    if args.revoke_platform_public:
        revoke_platform_public(parts)
        print("platform_public_connect=revoked")
    names = target_names(parts, args.also)
    print("targets=" + ",".join(names))
    for name in names:
        schemas = grant_database(parts, name)
        print(f"granted {name} schemas={len(schemas)}")
    if args.selftest:
        selftest(parts)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        text = str(exc)
        sys.stderr.write(type(exc).__name__ + "\n")
        if "password" in text.lower() or "://" in text:
            sys.stderr.write("연결 오류. 상세는 출력하지 않음\n")
        else:
            sys.stderr.write(text[:300] + "\n")
        raise SystemExit(1) from None
