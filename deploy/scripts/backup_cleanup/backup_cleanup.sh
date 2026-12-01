#!/usr/bin/env bash
# PAY003_TEST_MODE 시험에서만 _agent_tmp 아래 가짜 루트에
# .backup_cleanup_test_root 표식을 만든다. /opt 경로와 실제 버킷에는 만들지 않는다.
set -euo pipefail
umask 077

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
CONF=${PAY003_CONF:-"$SCRIPT_DIR/../platform_backup/platform_backup.conf"}
PYTHON=${PAY003_PYTHON:-python}
SINK=${PAY003_SINK:-aws}
SINK_DIR=${PAY003_SINK_DIR:-}

BUCKET=""
REGION=""
S3_PREFIX=""
LOCK_FILE=""
SERVER_SET_ROOT=""

load_conf() {
  local line key value
  [ -f "$CONF" ] || return 1
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line%$'\r'}
    case "$line" in ""|\#*) continue ;; esac
    key=${line%%=*}
    value=${line#*=}
    case "$key" in
      BUCKET) BUCKET=$value ;;
      REGION) REGION=$value ;;
      S3_PREFIX) S3_PREFIX=$value ;;
      LOCK_FILE) LOCK_FILE=$value ;;
      SERVER_SET_ROOT) SERVER_SET_ROOT=$value ;;
      *) ;;
    esac
  done < "$CONF"
}

apply_overrides() {
  [ -z "${PAY003_BUCKET:-}" ] || BUCKET=$PAY003_BUCKET
  [ -z "${PAY003_REGION:-}" ] || REGION=$PAY003_REGION
  [ -z "${PAY003_S3_PREFIX:-}" ] || S3_PREFIX=$PAY003_S3_PREFIX
  [ -z "${PAY003_LOCK_FILE:-}" ] || LOCK_FILE=$PAY003_LOCK_FILE
  [ -z "${PAY003_SERVER_SET_ROOT:-}" ] || SERVER_SET_ROOT=$PAY003_SERVER_SET_ROOT
}

die() {
  printf 'ERROR %s\n' "$*" >&2
  exit 1
}

is_set_id() {
  printf '%s' "$1" | grep -Eq '^[0-9]{8}T[0-9]{6}Z_[0-9a-f]{32}$'
}

set_epoch() {
  "$PYTHON" - "$1" <<'PY'
import datetime, sys
try:
    stamp = sys.argv[1].split("_", 1)[0]
    value = datetime.datetime.strptime(stamp, "%Y%m%dT%H%M%SZ")
    print(int(value.replace(tzinfo=datetime.timezone.utc).timestamp()))
except (IndexError, ValueError):
    raise SystemExit(1)
PY
}

clock_ok() {
  if [ "${PAY003_ASSUME_TIME_SYNC+x}" = x ]; then
    [ "$PAY003_ASSUME_TIME_SYNC" = 1 ] && fake_test_mode
    return $?
  fi
  command -v timedatectl >/dev/null 2>&1 || return 1
  [ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null || true)" = yes ]
}

check_backup_lock() {
  if [ "${PAY003_ASSUME_LOCK+x}" = x ]; then
    [ "$PAY003_ASSUME_LOCK" = 1 ] && fake_test_mode
    return $?
  fi
  [ -n "$LOCK_FILE" ] && [ -e "$LOCK_FILE" ] && [ ! -L "$LOCK_FILE" ] || return 1
  command -v flock >/dev/null 2>&1 || return 1
  exec 9>>"$LOCK_FILE"
  flock -n 9
}

test_root_with_marker() {
  local root="$1" resolved marker
  [ -n "$root" ] || return 1
  resolved=$(realpath -e -- "$root") || return 1
  [ -d "$resolved" ] || return 1
  marker="$resolved/.backup_cleanup_test_root"
  [ -f "$marker" ] && [ ! -L "$marker" ]
}

fake_test_mode() {
  [ "${PAY003_TEST_MODE:-}" = 1 ] || return 1
  test_root_with_marker "$SERVER_SET_ROOT" || return 1
  if [ "$SINK" = dir ]; then
    [ -n "$SINK_DIR" ] || return 1
    test_root_with_marker "$SINK_DIR" || return 1
    return 0
  fi
  if [ "$SINK" = aws ] && [ "${PAY003_FAKE_AWS:-}" = 1 ]; then
    [ "$BUCKET" = fake ] || return 1
    [ -n "${PAY003_FAKE_AWS_ROOT:-}" ] || return 1
    test_root_with_marker "$PAY003_FAKE_AWS_ROOT" || return 1
    return 0
  fi
  return 1
}

parse_complete() {
  "$PYTHON" -c '
import sys
text = sys.stdin.read()
lines = text.splitlines(keepends=True)
if len(lines) != 4 or any(not line.endswith("\n") or "\r" in line for line in lines):
    raise SystemExit(1)
expected = ("set_id", "created_utc", "dump.gpg", "config.gpg")
values = {}
for line, key in zip(lines, expected):
    name, sep, value = line[:-1].partition("=" if key in expected[:2] else " ")
    if key in expected[:2]:
        if name != key or not sep or not value or key in values:
            raise SystemExit(1)
        values[key] = value
    else:
        fields = line[:-1].split(" ")
        if len(fields) != 3 or fields[0] != key or key in values:
            raise SystemExit(1)
        digest, size = fields[1:]
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise SystemExit(1)
        if not size.isdigit():
            raise SystemExit(1)
        values[key] = digest + "\t" + size
if set(values) != set(expected):
    raise SystemExit(1)
print(values["set_id"], values["created_utc"], values["dump.gpg"], values["config.gpg"])
'
}

validate_complete() {
  local id="$1" text="$2" meta set_id created dump_meta config_meta
  meta=$(printf '%s' "$text" | parse_complete) || return 1
  IFS=' ' read -r set_id created dump_meta config_meta <<<"$meta"
  is_set_id "$set_id" || return 1
  [ "$set_id" = "$id" ] || return 1
  [ "$created" = "${id%%_*}" ] || return 1
  printf '%s\n' "$dump_meta" "$config_meta"
}

file_meta() {
  local path="$1" meta="$2" digest size expected_digest expected_size
  [ -f "$path" ] && [ ! -L "$path" ] || return 1
  digest=$(sha256sum -- "$path" | awk '{print $1}') || return 1
  size=$(wc -c < "$path" | tr -d ' ') || return 1
  IFS=$'\t' read -r expected_digest expected_size <<<"$meta"
  [ "$digest" = "$expected_digest" ] && [ "$size" = "$expected_size" ]
}

server_protected() {
  case "$1" in
    .backup_cleanup_test_root|ledger|gnupg|STUCK|backup.lock|backup.lock.watch|lock.fifo|failping.*|ch2_platform_*.dump.gpg|run_*)
      return 0 ;;
    *) return 1 ;;
  esac
}

server_entries_exact() {
  local dir="$1" name entries count
  entries=$(find "$dir" -mindepth 1 -maxdepth 1 -printf '%f\n' | sort) || return 1
  while IFS= read -r name; do
    case "$name" in dump.gpg|config.gpg|COMPLETE) ;; *) return 1 ;; esac
  done <<<"$entries"
  count=$(printf '%s\n' "$entries" | awk 'NF {n++} END {print n+0}') || return 1
  [ "$count" = 3 ]
}

validate_server_set() {
  local id="$1" dir="$SERVER_SET_ROOT/$1" text meta_dump meta_config
  local -a meta=()
  is_set_id "$id" || return 1
  [ -d "$dir" ] && [ ! -L "$dir" ] || return 1
  server_entries_exact "$dir" || return 1
  [ -f "$dir/COMPLETE" ] && [ ! -L "$dir/COMPLETE" ] || return 1
  text=$({ cat -- "$dir/COMPLETE"; printf '\001'; }) || return 1
  text=${text%$'\001'}
  mapfile -t meta < <(validate_complete "$id" "$text") || return 1
  [ "${#meta[@]}" -eq 2 ] || return 1
  meta_dump=${meta[0]}
  meta_config=${meta[1]}
  file_meta "$dir/dump.gpg" "$meta_dump" || return 1
  file_meta "$dir/config.gpg" "$meta_config" || return 1
}

server_inventory() {
  local path name paths
  [ -d "$SERVER_SET_ROOT" ] && [ ! -L "$SERVER_SET_ROOT" ] || die "missing server root"
  paths=$(find "$SERVER_SET_ROOT" -mindepth 1 -maxdepth 1 -printf '%p\n' | sort) \
    || die "server listing failed"
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    name=$(basename -- "$path")
    [ ! -L "$path" ] || die "unexpected server symlink: $name"
    if server_protected "$name"; then
      continue
    fi
    is_set_id "$name" || die "unexpected server entry: $name"
    validate_server_set "$name" || die "invalid server set: $name"
    printf '%s\n' "$name"
  done <<<"$paths"
}

aws_objects_json() {
  aws s3api list-objects-v2 --bucket "$BUCKET" --prefix "${S3_PREFIX}/" \
    --region "$REGION" --output json
}

aws_set_objects_json() {
  aws s3api list-objects-v2 --bucket "$BUCKET" --prefix "${S3_PREFIX}/$1/" \
    --region "$REGION" --output json
}

aws_versions_json() {
  aws s3api list-object-versions --bucket "$BUCKET" --prefix "${S3_PREFIX}/$1/" \
    --region "$REGION" --output json
}

parse_object_rows() {
  "$PYTHON" -c '
import json, sys
data=json.load(sys.stdin)
if not isinstance(data, dict) or data.get("IsTruncated") not in (False, None):
    raise SystemExit(1)
for item in data.get("Contents") or []:
    if not isinstance(item, dict) or not isinstance(item.get("Key"), str):
        raise SystemExit(1)
    size=item.get("Size")
    if not isinstance(size, int) or size < 0:
        raise SystemExit(1)
    print(item["Key"] + "\t" + str(size))
'
}

parse_version_rows() {
  "$PYTHON" -c '
import json, sys
data=json.load(sys.stdin)
if not isinstance(data, dict) or data.get("IsTruncated") not in (False, None):
    raise SystemExit(1)
for group in ("Versions", "DeleteMarkers"):
    for item in data.get(group) or []:
        if not isinstance(item, dict) or not isinstance(item.get("Key"), str):
            raise SystemExit(1)
        version=item.get("VersionId")
        if not isinstance(version, str) or not version:
            raise SystemExit(1)
        print(group + "\t" + item["Key"] + "\t" + version)
'
}

bucket_objects_local() {
  local dir="$SINK_DIR/$S3_PREFIX/$1" path name
  [ -d "$dir" ] && [ ! -L "$dir" ] || return 1
  while IFS= read -r path; do
    name=$(basename -- "$path")
    [ -f "$path" ] && [ ! -L "$path" ] || return 1
    case "$name" in dump.gpg|config.gpg|COMPLETE) ;;
      *) return 1 ;;
    esac
    printf '%s\t%s\n' "${S3_PREFIX}/$1/$name" "$(wc -c < "$path" | tr -d ' ')"
  done < <(find "$dir" -mindepth 1 -maxdepth 1 -printf '%p\n' | sort)
}

bucket_versions_local() {
  [ -f "${PAY003_LOCAL_VERSIONS:-}" ] || return 0
  cat -- "$PAY003_LOCAL_VERSIONS"
}

bucket_objects() {
  if [ "$SINK" = dir ]; then
    bucket_objects_local "$1"
  else
    aws_set_objects_json "$1" | parse_object_rows
  fi
}

bucket_complete() {
  local id="$1"
  if [ "$SINK" = dir ]; then
    { cat -- "$SINK_DIR/$S3_PREFIX/$id/COMPLETE"; printf '\001'; }
  else
    { aws s3 cp --only-show-errors --region "$REGION" \
        "s3://${BUCKET}/${S3_PREFIX}/${id}/COMPLETE" -; printf '\001'; }
  fi
}

bucket_sha() {
  local id="$1" name="$2" path
  if [ "$SINK" = dir ]; then
    path="$SINK_DIR/$S3_PREFIX/$id/$name"
    sha256sum -- "$path" | awk '{print $1}'
  else
    aws s3 cp --only-show-errors --region "$REGION" \
      "s3://${BUCKET}/${S3_PREFIX}/${id}/${name}" - | sha256sum | awk '{print $1}'
  fi
}

validate_bucket_current_rows() {
  local id="$1" rows="$2" key size base="${S3_PREFIX}/$1/" count=0
  declare -A seen=()
  while IFS=$'\t' read -r key size; do
    [ -n "$key" ] || continue
    case "$key" in
      "${base}dump.gpg"|\
      "${base}config.gpg"|\
      "${base}COMPLETE") ;;
      *) return 1 ;;
    esac
    [ -z "${seen[$key]+x}" ] || return 1
    seen["$key"]=1
    count=$((count + 1))
  done <<<"$rows"
  [ "$count" = 3 ] || return 1
  [ -n "${seen[${base}dump.gpg]+x}" ] &&
    [ -n "${seen[${base}config.gpg]+x}" ] &&
    [ -n "${seen[${base}COMPLETE]+x}" ]
}

validate_bucket_version_rows() {
  local id="$1" version_rows="$2" kind key version prefix="${S3_PREFIX}/$1/"
  while IFS=$'\t' read -r kind key version; do
    [ -n "$key" ] || continue
    case "$key" in
      "${prefix}dump.gpg"|\
      "${prefix}config.gpg"|\
      "${prefix}COMPLETE") ;;
      *) return 1 ;;
    esac
    [ -n "$version" ] || return 1
  done <<<"$version_rows"
}

validate_bucket_set() {
  local id="$1" rows text base key size meta_dump meta_config expected_size
  local -a meta=()
  rows=$(bucket_objects "$id") || return 1
  text=$(bucket_complete "$id") || return 1
  text=${text%$'\001'}
  mapfile -t meta < <(validate_complete "$id" "$text") || return 1
  [ "${#meta[@]}" -eq 2 ] || return 1
  meta_dump=${meta[0]}
  meta_config=${meta[1]}
  base="${S3_PREFIX}/${id}/"
  validate_bucket_current_rows "$id" "$rows" || return 1
  [ "$(printf '%s\n' "$rows" | awk 'NF { n++ } END { print n+0 }')" = 3 ] || return 1
  while IFS=$'\t' read -r key size; do
    [ -n "$key" ] || continue
    case "$key" in
      "${base}dump.gpg") expected_size=${meta_dump#*$'\t'} ;;
      "${base}config.gpg") expected_size=${meta_config#*$'\t'} ;;
      "${base}COMPLETE") expected_size=$(printf '%s' "$text" | wc -c | tr -d ' ') ;;
      *) return 1 ;;
    esac
    [ "$size" = "$expected_size" ] || return 1
  done <<<"$rows"
  if [ "$SINK" = dir ]; then
    file_meta "$SINK_DIR/$base/dump.gpg" "$meta_dump" || return 1
    file_meta "$SINK_DIR/$base/config.gpg" "$meta_config" || return 1
  else
    [ "$(bucket_sha "$id" dump.gpg)" = "${meta_dump%%$'\t'*}" ] || return 1
    [ "$(bucket_sha "$id" config.gpg)" = "${meta_config%%$'\t'*}" ] || return 1
  fi
  validate_bucket_versions "$id"
}

validate_bucket_versions() {
  local id="$1" version_rows=""
  if [ "$SINK" = dir ]; then
    version_rows=$(bucket_versions_local "$id") || return 1
  else
    version_rows=$(aws_versions_json "$id" | parse_version_rows) || return 1
  fi
  validate_bucket_version_rows "$id" "$version_rows"
}

bucket_inventory() {
  local row key id path paths objects object_rows
  local -a valid_ids=()
  declare -A ids=()
  if [ "$SINK" = dir ]; then
    [ -d "$SINK_DIR/$S3_PREFIX" ] && [ ! -L "$SINK_DIR/$S3_PREFIX" ] \
      || die "missing local bucket root"
    paths=$(find "$SINK_DIR/$S3_PREFIX" -mindepth 1 -maxdepth 1 -printf '%p\n' | sort) \
      || die "local bucket listing failed"
    while IFS= read -r path; do
      id=$(basename -- "$path")
      [ -n "$id" ] || continue
      [ "$id" = .backup_cleanup_test_root ] && continue
      [ -d "$path" ] && [ ! -L "$path" ] || die "unexpected bucket entry: $id"
      is_set_id "$id" || die "unexpected bucket set: $id"
      ids["$id"]=1
    done <<<"$paths"
  else
    objects=$(aws_objects_json) || die "bucket list failed"
    object_rows=$(printf '%s' "$objects" | parse_object_rows) || die "bucket JSON parse failed"
    while IFS=$'\t' read -r key _; do
      [ -n "$key" ] || continue
      case "$key" in
        "$S3_PREFIX"/*/*)
          id=${key#"$S3_PREFIX"/}
          id=${id%%/*}
          is_set_id "$id" || die "unexpected bucket key: $key"
          ids["$id"]=1 ;;
        *) die "unexpected bucket key: $key" ;;
      esac
    done <<<"$object_rows"
  fi
  for id in "${!ids[@]}"; do
    validate_bucket_set "$id" || die "invalid bucket set: $id"
    valid_ids+=("$id")
  done
  printf '%s\n' "${valid_ids[@]}" | sort
}

ordered_ids() {
  "$PYTHON" -c '
import datetime, sys
rows=[]
for raw in sys.stdin:
    raw=raw.strip()
    if not raw: continue
    stamp=raw.split("_",1)[0]
    epoch=int(datetime.datetime.strptime(stamp,"%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc).timestamp())
    rows.append((epoch,raw))
for epoch, raw in sorted(rows, reverse=True):
    print(str(epoch)+"\t"+raw)
'
}

candidate_ids() {
  local location="$1" minimum="$2" age_days="$3" ids total index epoch id cutoff now ordered
  if [ "$location" = server ]; then
    ids=$(server_inventory) || return 1
  else
    ids=$(bucket_inventory) || return 1
  fi
  total=$(printf '%s\n' "$ids" | awk 'NF {n++} END {print n+0}')
  [ "$total" -ge "$minimum" ] || return 0
  now=$(date -u +%s)
  cutoff=$((now - age_days * 86400))
  index=0
  ordered=$(printf '%s\n' "$ids" | ordered_ids) || return 1
  while IFS=$'\t' read -r epoch id; do
    if [ "$index" -lt "$minimum" ]; then
      index=$((index + 1))
      continue
    fi
    if [ "$epoch" -lt "$cutoff" ]; then
      printf '%s\n' "$id"
    fi
    index=$((index + 1))
  done <<<"$ordered"
}

print_location() {
  local location="$1" minimum="$2" age_days="$3" ids candidates candidate id reason
  if [ "$location" = server ]; then
    ids=$(server_inventory) || die "server inventory failed"
  else
    ids=$(bucket_inventory) || die "bucket inventory failed"
  fi
  candidates=$(candidate_ids "$location" "$minimum" "$age_days") \
    || die "$location candidate calculation failed"
  printf '%s\n' "$ids" | while IFS= read -r id; do
    [ -n "$id" ] || continue
    candidate=no
    printf '%s\n' "$candidates" | grep -Fx "$id" >/dev/null && candidate=yes
    if [ "$candidate" = yes ]; then
      reason="older-than-${age_days}d-outside-latest-${minimum}"
    else
      reason="retained-minimum-or-within-age"
    fi
    printf '%s\t%s\t%s\tOK\t3\t%s\t%s\n' \
      "$location" "$id" "${id%%_*}" "$candidate" "$reason"
  done
}

delete_server_set() {
  local id="$1" dir="$SERVER_SET_ROOT/$1" name
  validate_server_set "$id" || return 1
  for name in dump.gpg config.gpg COMPLETE; do
    rm -f -- "$dir/$name" || return 1
  done
  rmdir -- "$dir" || return 1
}

delete_bucket_set() {
  local id="$1" row kind key version objects object_rows version_rows
  validate_bucket_set "$id" || return 1
  if [ "$SINK" = dir ]; then
    for key in dump.gpg config.gpg COMPLETE; do
      rm -f -- "$SINK_DIR/$S3_PREFIX/$id/$key" || return 1
    done
    rmdir -- "$SINK_DIR/$S3_PREFIX/$id" || return 1
    return 0
  fi
  objects=$(aws_set_objects_json "$id") || return 1
  object_rows=$(printf '%s' "$objects" | parse_object_rows) || return 1
  validate_bucket_current_rows "$id" "$object_rows" || return 1
  while IFS=$'\t' read -r key _; do
    [ -n "$key" ] || continue
    if ! aws s3api delete-object --bucket "$BUCKET" --key "$key" \
      --region "$REGION" >/dev/null; then
      return 1
    fi
  done <<<"$object_rows"
  version_rows=$(aws_versions_json "$id" | parse_version_rows) || return 1
  validate_bucket_version_rows "$id" "$version_rows" || return 1
  while IFS=$'\t' read -r kind key version; do
    [ -n "$key" ] || continue
    if ! aws s3api delete-object --bucket "$BUCKET" --key "$key" \
      --version-id "$version" --region "$REGION" >/dev/null; then
      return 1
    fi
  done <<<"$version_rows"
  objects=$(aws_set_objects_json "$id") || return 1
  object_rows=$(printf '%s' "$objects" | parse_object_rows) || return 1
  [ -z "$(printf '%s\n' "$object_rows" | awk -v p="${S3_PREFIX}/$id/" 'index($1,p)==1 {print}')" ] || return 1
  version_rows=$(aws_versions_json "$id" | parse_version_rows) || return 1
  [ -z "$version_rows" ] || return 1
}

main() {
  local command="${1:-list}" ids id candidates delete_location minimum age_days
  shift || true
  load_conf || die "cannot read configuration"
  apply_overrides
  [ -n "$BUCKET" ] && [ -n "$REGION" ] && [ -n "$S3_PREFIX" ] && [ -n "$LOCK_FILE" ] && [ -n "$SERVER_SET_ROOT" ] \
    || die "incomplete configuration"
  clock_ok || die "clock is not synchronized"
  check_backup_lock || die "backup lock is held or cannot be checked"
  case "$command" in
    list)
      [ "$#" -eq 0 ] || die "list takes no arguments"
      printf 'location\tset_id\tcreated_utc\tCOMPLETE\tfiles\tcandidate\treason\n'
      print_location server 3 14
      print_location bucket 7 30
      ;;
    delete)
      [ "$#" -gt 0 ] || die "delete requires location and set IDs"
      delete_location="$1"
      shift
      case "$delete_location" in
        server) minimum=3; age_days=14 ;;
        bucket) minimum=7; age_days=30 ;;
        *) die "usage: $0 delete [server|bucket] SET_ID ..." ;;
      esac
      [ "$#" -gt 0 ] || die "delete requires set IDs"
      declare -A seen=()
      for id in "$@"; do
        is_set_id "$id" || die "invalid set ID: $id"
        [ -z "${seen[$id]+x}" ] || die "duplicate set ID: $id"
        seen["$id"]=1
      done
      if ! candidates=$(candidate_ids "$delete_location" "$minimum" "$age_days"); then
        die "$delete_location candidate calculation failed"
      fi
      for id in "$@"; do
        printf '%s\n' "$candidates" | grep -Fx "$id" >/dev/null \
          || die "set is not a current $delete_location candidate: $id"
      done
      printf 'approved candidates:\n'
      printf '%s\n' "$@"
      for id in "$@"; do
        if [ "$delete_location" = server ]; then
          if ! delete_server_set "$id"; then
            printf 'stopped: server set %s remains or was partially removed\n' "$id" >&2
            exit 1
          fi
        else
          if ! delete_bucket_set "$id"; then
            printf 'stopped: bucket set %s may be partially removed\n' "$id" >&2
            exit 1
          fi
        fi
        printf 'deleted %s\n' "$id"
      done
      ;;
    *) die "usage: $0 [list|delete server|bucket SET_ID ...]" ;;
  esac
}

main "$@"
