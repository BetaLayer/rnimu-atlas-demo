#!/usr/bin/env bash
set -euo pipefail
umask 077
role=${1:-member}
if [[ ! -t 1 ]]; then echo 'Откройте личный интерактивный терминал владельца для выдачи кода.' >&2; exit 1; fi
if [[ "$role" != member && "$role" != curator || $# -gt 2 ]]; then
    echo 'Usage: scripts/invite.sh [member|curator] ["Метка"]' >&2
    exit 2
fi
root=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
if [[ ! -x "$root/.venv/bin/python" ]]; then echo 'Сначала запустите bash scripts/start-pilot.sh.' >&2; exit 1; fi
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
"$root/.venv/bin/python" "$root/service/manage.py" --data "$root/.pilot-data" invite \
    --role "$role" --label "${2:-}" --days 7 --output "$tmp/code" >/dev/null
printf 'Одноразовый код (%s, 7 дней): ' "$role" >/dev/tty
cat "$tmp/code" >/dev/tty
