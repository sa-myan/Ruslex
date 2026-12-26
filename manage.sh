#!/bin/sh
# VPS-only project commands. Only publish/unpublish touches shared Caddy config.
set -eu
cd "$(dirname "$0")"
command=${1:-help}
shift || true
maintain_storage() {
  python3 -B scripts/storage.py maintain >&2 || echo 'Storage maintenance failed. Check ./manage.sh storage plan.' >&2
}
maintain_web_images() {
  python3 -B scripts/reclaim.py maintain --build web >&2 || echo 'Extended storage maintenance failed. See ./manage.sh storage reclaim plan.' >&2
}
case "$command" in
  automation) exec python3 -B scripts/review_runner.py "$@" ;;
  storage)
    if [ "${1:-}" = reclaim ]; then
      shift
      python3 -B scripts/reclaim.py "$@"
    else
      python3 -B scripts/storage.py "$@"
    fi
    ;;
  init|install) python3 scripts/install.py "$@" ;;
  publish) python3 scripts/proxy.py publish "$@" ;;
  unpublish) python3 scripts/proxy.py unpublish "$@" ;;
  doctor|preflight) python3 scripts/release.py preflight --allow-dirty "$@" ;;
  build) python3 scripts/release.py build "$@"; maintain_web_images ;;
  migrate) echo "Use ./manage.sh deploy for the coordinated database upgrade." >&2; exit 2 ;;
  repair)
    case " $* " in *" --apply "*) echo 'Use ./manage.sh deploy for the checked maintenance upgrade.' >&2; exit 2 ;; esac
    case " $* " in *" --rehearse "*) python3 -B scripts/storage.py check repair ;; esac
    docker compose run --rm --no-deps --entrypoint python web manage.py repair_lexicon "$@"
    ;;
  deploy|update) python3 scripts/release.py deploy "$@"; maintain_storage; maintain_web_images ;;
  health) python3 scripts/release.py health ;;
  lock) docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/frontend:/frontend" -w /frontend node:22-alpine npm install --package-lock-only --ignore-scripts --no-audit --no-fund ;;
  status) docker compose ps -a ;;
  logs) docker compose logs -f --tail=100 web ;;
  check) docker compose exec web python manage.py check_lexicon; docker compose exec web python manage.py check ;;
  backup) python3 scripts/backup.py "$@"; maintain_storage ;;
  restore) python3 scripts/restore.py "$@" ;;
  stop) docker compose stop web ;;
  start) docker compose up -d --no-deps web ;;
  disable) docker compose stop web; python3 scripts/proxy.py unpublish ;;
  remove-containers) docker compose down --remove-orphans ;;
  admin) docker compose exec web python manage.py createsuperuser "$@" ;;
  shell) docker compose exec web python manage.py shell ;;
  test)
    # Only a read-only lexicon source is supplied. The smoke runner creates
    # its own isolated lexicon/admin copies in a disposable Docker volume.
    # The test has no network and no access to OpenRussian or AI credentials.
    [ -f .env ] || { echo 'Missing .env; run ./manage.sh init first.' >&2; exit 1; }
    data_root=$(sed -n 's/^DATA_ROOT=//p' .env | tail -n 1)
    uid=$(sed -n 's/^PUID=//p' .env | tail -n 1)
    gid=$(sed -n 's/^PGID=//p' .env | tail -n 1)
    case "$data_root" in /*) ;; *) echo 'DATA_ROOT must be an absolute path' >&2; exit 1 ;; esac
    case "$uid" in ''|*[!0-9]*) echo 'PUID must be numeric' >&2; exit 1 ;; esac
    case "$gid" in ''|*[!0-9]*) echo 'PGID must be numeric' >&2; exit 1 ;; esac
    python3 -B scripts/storage.py check test
    docker run --rm --network none --read-only \
      --mount type=volume,destination=/tmp \
      --user "$uid:$gid" \
      -v "$data_root/lexicon:/data/lexicon:ro" \
      -e DATA_DIR=/data \
      -e DJANGO_SECRET_KEY=isolated-smoke-test-only \
      --entrypoint python ruslex:local /app/scripts/smoke_test.py
    ;;
  *) printf '%s\n' 'Usage: ./manage.sh {init|publish|unpublish|doctor|lock|build|migrate|repair|deploy|health|status|logs|check|storage|backup|restore|start|stop|disable|remove-containers|admin|shell|test|automation}';;
esac
