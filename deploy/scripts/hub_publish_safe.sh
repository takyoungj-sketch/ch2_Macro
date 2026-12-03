#!/usr/bin/env bash
# 수동 실행 전용. cron이나 다른 배포 스크립트에 등록하지 않는다.
# Usage: sudo bash /opt/ch2_Macro/deploy/scripts/hub_publish_safe.sh [--confirm-deletions]
set -euo pipefail

CANON_HUB_SRC="/opt/ch2_Macro/deploy/hub"
CANON_HUB_DEST="/var/www/ch2data-hub"
CANON_DEPLOY_HUB="/opt/ch2_Macro/deploy/scripts/deploy-hub.sh"
BACKUP_ROOT="${BACKUP_ROOT:-/opt/ch2_Macro/deploy_backup}"
PUBLIC_BASE="${PUBLIC_BASE:-https://ch2data.com}"
CONFIRM=0
BACKUP=""
BACKUP_VERIFIED=0
temps=()

if [[ "${HUB_PUBLISH_TEST:-}" == "1" ]]; then
  HUB_SRC="${HUB_SRC:-$CANON_HUB_SRC}"
  HUB_DEST="${HUB_DEST:-$CANON_HUB_DEST}"
  DEPLOY_HUB="${DEPLOY_HUB:-$CANON_DEPLOY_HUB}"
else
  if [[ -n "${HUB_SRC:-}" && "$HUB_SRC" != "$CANON_HUB_SRC" ]]; then
    echo "stop: HUB_SRC is fixed: $CANON_HUB_SRC" >&2
    exit 1
  fi
  if [[ -n "${HUB_DEST:-}" && "$HUB_DEST" != "$CANON_HUB_DEST" ]]; then
    echo "stop: HUB_DEST is fixed: $CANON_HUB_DEST" >&2
    exit 1
  fi
  if [[ -n "${DEPLOY_HUB:-}" && "$DEPLOY_HUB" != "$CANON_DEPLOY_HUB" ]]; then
    echo "stop: DEPLOY_HUB is fixed outside test mode" >&2
    exit 1
  fi
  HUB_SRC="$CANON_HUB_SRC"
  HUB_DEST="$CANON_HUB_DEST"
  DEPLOY_HUB="$CANON_DEPLOY_HUB"
fi

cleanup() {
  local item
  if [[ ${#temps[@]} -eq 0 ]]; then
    return 0
  fi
  for item in "${temps[@]}"; do
    rm -f "$item"
  done
}
trap cleanup EXIT

make_temp() {
  LAST_TEMP=$(mktemp)
  temps+=("$LAST_TEMP")
}

rollback_line() {
  printf "ROLLBACK: rsync -a --delete --exclude learn-stats-scripts %q/ %q/\n" "$BACKUP" "$HUB_DEST"
}

die() {
  echo "$*" >&2
  if [[ "$BACKUP_VERIFIED" == 1 ]]; then
    if [[ -n "$BACKUP" && -d "$BACKUP" ]]; then
      rollback_line >&2
    fi
  elif [[ -n "$BACKUP" && -d "$BACKUP" ]]; then
    echo "보관 검증 실패 — 공개 루트는 바뀌지 않았다. 이 보관 폴더로 되돌리지 말 것" >&2
  fi
  exit 1
}

require_source_files() {
  local rel
  local required=(
    index.html
    privacy/index.html
    account-delete/index.html
    refund/index.html
    terms/index.html
    style.css
    learn/stats/index.html
  )
  for rel in "${required[@]}"; do
    if [[ ! -f "$HUB_SRC/$rel" ]]; then
      die "stop: required source missing: $HUB_SRC/$rel"
    fi
  done
}

step_a() {
  local stamp src_list dest_list src_n dest_n
  stamp="${HUB_PUBLISH_STAMP:-$(date -u +%Y%m%d_%H%M%S)}"
  BACKUP="$BACKUP_ROOT/${stamp}_hub-public"
  if [[ -e "$BACKUP" ]]; then
    echo "stop: backup already exists: $BACKUP" >&2
    exit 1
  fi
  mkdir "$BACKUP"
  cp -a "$HUB_DEST/." "$BACKUP/"
  make_temp
  src_list=$LAST_TEMP
  make_temp
  dest_list=$LAST_TEMP
  if ! find "$HUB_DEST" -type f -print > "$src_list"; then
    die "stop: file inventory failed: $HUB_DEST"
  fi
  if ! find "$BACKUP" -type f -print > "$dest_list"; then
    die "stop: file inventory failed: $BACKUP"
  fi
  src_n=$(wc -l < "$src_list" | tr -d '[:space:]')
  dest_n=$(wc -l < "$dest_list" | tr -d '[:space:]')
  if [[ "$src_n" != "$dest_n" ]]; then
    die "stop: backup file count $dest_n != public file count $src_n"
  fi
  BACKUP_VERIFIED=1
  echo "BACKUP=$BACKUP"
  echo "BACKUP_FILES=$src_n"
}

step_b() {
  require_source_files
}

move_tree_item() {
  local src="$1"
  local base="$2"
  local dest_root="$3"
  local rel dest
  rel="${src#"$base"/}"
  dest="$dest_root/$rel"
  mkdir -p "$(dirname "$dest")"
  mv -n "$src" "$dest"
}

step_c() {
  local stats="$HUB_DEST/learn/stats"
  local moved="$BACKUP/learn-stats-scripts"
  local dirs files sorted item left
  mkdir "$moved"
  make_temp
  dirs=$LAST_TEMP
  make_temp
  files=$LAST_TEMP
  make_temp
  sorted=$LAST_TEMP
  make_temp
  left=$LAST_TEMP
  if [[ -d "$stats" ]]; then
    if ! find "$stats" -type d -name '__pycache__' -print > "$dirs"; then
      die "stop: __pycache__ inventory failed"
    fi
    if ! find "$stats" -type f -name '*.py' -print > "$files"; then
      die "stop: python inventory failed"
    fi
  else
    : > "$dirs"
    : > "$files"
  fi
  sort -r "$dirs" > "$sorted"
  while IFS= read -r item || [[ -n "${item:-}" ]]; do
    [[ -z "${item:-}" ]] && continue
    [[ -d "$item" ]] || continue
    move_tree_item "$item" "$stats" "$moved"
  done < "$sorted"
  while IFS= read -r item || [[ -n "${item:-}" ]]; do
    [[ -z "${item:-}" ]] && continue
    [[ -f "$item" ]] || continue
    move_tree_item "$item" "$stats" "$moved"
  done < "$files"
  if ! find "$HUB_DEST" \( -type f -name '*.py' -o -type d -name '__pycache__' \) -print > "$left"; then
    die "stop: leftover inventory failed"
  fi
  if [[ -s "$left" ]]; then
    echo "stop: python or __pycache__ remains in the public root" >&2
    cat "$left" >&2
    die "stop: public python cleanup is incomplete"
  fi
  cp "$files" "$moved/moved-py.list"
  cp "$dirs" "$moved/moved-pycache.list"
}

step_d() {
  local dry matches
  make_temp
  dry=$LAST_TEMP
  make_temp
  matches=$LAST_TEMP
  echo "==> rsync dry-run"
  if ! rsync -a --delete --dry-run --itemize-changes \
    --exclude board \
    --exclude admin \
    --exclude 'learn/stats/*.py' \
    --exclude 'learn/stats/**/*.py' \
    --exclude 'learn/stats/__pycache__/' \
    --exclude 'learn/stats/**/__pycache__/' \
    "$HUB_SRC/" "$HUB_DEST/" > "$dry"; then
    die "stop: rsync dry-run failed"
  fi
  cat "$dry"
  if [[ ! -f "$dry" || ! -r "$dry" ]]; then
    die "stop: rsync dry-run output is unreadable"
  fi
  local grep_code
  set +e
  grep -F '*deleting' "$dry" > "$matches"
  grep_code=$?
  set -e
  if [[ "$grep_code" -eq 0 ]]; then
    if [[ "$CONFIRM" -ne 1 ]]; then
      echo "stop: rsync would delete files. Review the list and re-run with --confirm-deletions." >&2
      cat "$matches" >&2
      die "stop: deletion requires confirmation"
    fi
    echo "==> deletions confirmed"
    cat "$matches"
  elif [[ "$grep_code" -ne 1 ]]; then
    die "stop: deletion list could not be read"
  fi
}

step_e() {
  if [[ "${HUB_PUBLISH_TEST:-}" == "1" ]]; then
    if [[ "$DEPLOY_HUB" == "$CANON_DEPLOY_HUB" || ! -f "$DEPLOY_HUB" ]]; then
      die "stop: test mode refuses the real deploy-hub.sh"
    fi
    echo "==> test deploy-hub"
    bash "$DEPLOY_HUB"
    return 0
  fi
  echo "==> deploy-hub.sh"
  CH2_ALLOW_SERVER_DEPLOY=1 bash "$CANON_DEPLOY_HUB"
}

http_code() {
  local url="$1"
  curl -s -o /dev/null -w '%{http_code}' "$url"
}

expect_code() {
  local url="$1"
  local want="$2"
  local got
  got=$(http_code "$url")
  if [[ "$got" != "$want" ]]; then
    die "stop: $url returned $got, expected $want"
  fi
  echo "OK $got $url"
}

step_f() {
  local rel list n url
  require_public_files() {
    local item
    local required=(
      index.html
      privacy/index.html
      account-delete/index.html
      refund/index.html
      terms/index.html
      style.css
      learn/stats/index.html
    )
    for item in "${required[@]}"; do
      if [[ ! -f "$HUB_DEST/$item" ]]; then
        die "stop: public file missing after publish: $HUB_DEST/$item"
      fi
    done
  }
  require_public_files
  expect_code "$PUBLIC_BASE/privacy/" 200
  expect_code "$PUBLIC_BASE/account-delete/" 200
  expect_code "$PUBLIC_BASE/learn/stats/" 200
  list="$BACKUP/learn-stats-scripts/moved-py.list"
  n=0
  if [[ ! -s "$list" ]]; then
    make_temp
    list=$LAST_TEMP
    if [[ -d "$HUB_SRC/learn/stats" ]]; then
      if ! find "$HUB_SRC/learn/stats" -type f -name '*.py' -print > "$list"; then
        die "stop: source python inventory failed"
      fi
    else
      : > "$list"
    fi
    while IFS= read -r rel || [[ -n "${rel:-}" ]]; do
      [[ -z "${rel:-}" ]] && continue
      rel="${rel#"$HUB_SRC"/}"
      url="$PUBLIC_BASE/$rel"
      expect_code "$url" 404
      n=$((n + 1))
      if [[ "$n" -ge 3 ]]; then
        break
      fi
    done < "$list"
  else
    while IFS= read -r rel || [[ -n "${rel:-}" ]]; do
      [[ -z "${rel:-}" ]] && continue
      rel="${rel#"$HUB_DEST"/}"
      url="$PUBLIC_BASE/$rel"
      expect_code "$url" 404
      n=$((n + 1))
      if [[ "$n" -ge 3 ]]; then
        break
      fi
    done < "$list"
  fi
  list="$BACKUP/learn-stats-scripts/moved-pycache.list"
  if [[ -f "$list" ]]; then
    while IFS= read -r rel || [[ -n "${rel:-}" ]]; do
      [[ -z "${rel:-}" ]] && continue
      rel="${rel#"$HUB_DEST"/}"
      url="$PUBLIC_BASE/$rel/"
      expect_code "$url" 404
      break
    done < "$list"
  fi
}

main() {
  if [[ $# -gt 1 ]]; then
    echo "usage: hub_publish_safe.sh [--confirm-deletions]" >&2
    exit 2
  fi
  if [[ "${1:-}" == "--confirm-deletions" ]]; then
    CONFIRM=1
  elif [[ -n "${1:-}" ]]; then
    echo "usage: hub_publish_safe.sh [--confirm-deletions]" >&2
    exit 2
  fi
  step_a
  step_b
  step_c
  step_d
  step_e
  step_f
  if [[ "$BACKUP_VERIFIED" == 1 ]]; then
    rollback_line
  fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
