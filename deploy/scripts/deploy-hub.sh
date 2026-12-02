#!/usr/bin/env bash
if [ "${CH2_ALLOW_SERVER_DEPLOY:-}" != 1 ]; then
  echo "거부: CH2_ALLOW_SERVER_DEPLOY=1 이 없으면 실행하지 않는다." >&2
  exit 2
fi
# CH2 DATA hub — static files to /var/www/ch2data-hub + nginx site enable
# Usage: sudo bash /opt/ch2_Macro/deploy/scripts/deploy-hub.sh
set -euo pipefail

REPO_ROOT="/opt/ch2_Macro"
HUB_SRC="$REPO_ROOT/deploy/hub"
HUB_DEST="/var/www/ch2data-hub"
NGINX_SITE="/etc/nginx/sites-available/ch2data-hub"
NGINX_ENABLED="/etc/nginx/sites-enabled/ch2data-hub"

if [[ ! -d "$HUB_SRC" ]]; then
  echo "ERROR: hub source missing: $HUB_SRC" >&2
  exit 1
fi

echo "==> sync hub static files"
sudo mkdir -p "$HUB_DEST"
# learn/stats 의 생성 스크립트와 바이트코드는 git에 남기되 공개 허브에는 복사하지 않는다.
# --delete-excluded 는 쓰지 않는다. 이미 공개된 파일은 배포 절차에서 공개 폴더 밖으로 옮긴다.
sudo rsync -a --delete \
  --exclude board \
  --exclude admin \
  --exclude 'learn/stats/*.py' \
  --exclude 'learn/stats/**/*.py' \
  --exclude 'learn/stats/__pycache__/' \
  --exclude 'learn/stats/**/__pycache__/' \
  "$HUB_SRC/" "$HUB_DEST/"
if [[ -d "$REPO_ROOT/deploy/board/public" ]]; then
  echo "==> sync board UI into hub /board/"
  sudo mkdir -p "$HUB_DEST/board"
  sudo rsync -a "$REPO_ROOT/deploy/board/public/" "$HUB_DEST/board/"
fi
if [[ -d "$REPO_ROOT/deploy/admin/public" ]]; then
  echo "==> sync admin UI into hub /admin/"
  sudo mkdir -p "$HUB_DEST/admin"
  sudo rsync -a "$REPO_ROOT/deploy/admin/public/" "$HUB_DEST/admin/"
fi
sudo chown -R www-data:www-data "$HUB_DEST"

echo "==> nginx site ch2data-hub"
# OPS-006 점검 모드 조각. 사이트·랩 설정이 include 하므로 먼저 설치한다(템플릿이 없으면 여기서 멈춘다). 깃발 파일은 만들지 않는다.
sudo install -m 644 "$REPO_ROOT/deploy/templates/nginx-ch2-maintenance.snippet" /etc/nginx/snippets/ch2-maintenance.conf
sudo cp "$REPO_ROOT/deploy/templates/nginx-ch2data-hub.conf" "$NGINX_SITE"
sudo ln -sf "$NGINX_SITE" "$NGINX_ENABLED"

echo "==> reload nginx"
sudo nginx -t
sudo systemctl reload nginx

echo "OK: hub deployed to $HUB_DEST"
