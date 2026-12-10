#!/usr/bin/env bash
# Start one atlas and its reconstruction scheduler in this checkout.
set -euo pipefail
umask 077
root=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
cd "$root"
if [[ ${RNIMU_PUBLIC_ENROLLMENT:-0} == 1 ]]; then
    data="$root/.public-atlas-data"
else
    data="$root/.pilot-data"
fi
venv="$root/.venv"
mkdir -p "$data"
exec 8>"$data/install.lock"
flock 8
if [[ ${1:-} == --stop && $# == 1 ]]; then
    exec 9>"$data/server.lock"
    if ! flock -n 9; then
        pid=$(cat "$data/server.pid" 2>/dev/null || true)
        if [[ ! "$pid" =~ ^[1-9][0-9]*$ || ! "/proc/$pid/fd/9" -ef "$data/server.lock" ]]; then
            echo 'Не удалось подтвердить процесс атласа. Проверьте владельца server.lock.' >&2
            exit 1
        fi
        kill -TERM "$pid"
        flock -w 30 9 || { echo 'Атлас ещё завершает запись. Проверьте журнал перед переносом.' >&2; exit 1; }
    fi
    rm -f "$data/server.pid"
    echo 'Атлас остановлен.'
    exit 0
fi
if [[ ! -x "$venv/bin/python" ]]; then
    python3 -m venv "$venv"
fi
requirements=$(sha256sum service/requirements.txt scripts/pilot-constraints.txt | sha256sum | cut -d' ' -f1)
if [[ ! -f "$venv/.installed" || $(<"$venv/.installed") != "$requirements" ]]; then
    "$venv/bin/python" -m pip install --only-binary=:all: -c scripts/pilot-constraints.txt -r service/requirements.txt
    "$venv/bin/python" -m pip check
    "$venv/bin/python" scripts/check-pilot-versions.py
    printf '%s\n' "$requirements" >"$venv/.installed"
fi
if [[ ${1:-} == --install && $# == 1 ]]; then exit 0; fi
if (( $# != 0 )); then echo 'Usage: scripts/start-pilot.sh [--install|--stop]' >&2; exit 2; fi
for file in service/app.py service/static/participant-atlas.html model/rnimu.forma; do
    [[ -s "$file" ]] || { echo "Отсутствует $file" >&2; exit 1; }
done
[[ -x forma/forma ]] || { echo "Требуется исполняемый файл forma/forma" >&2; exit 1; }
port=${RNIMU_PILOT_PORT:-3000}
[[ "$port" =~ ^[1-9][0-9]{0,4}$ ]] && (( 10#$port < 65536 )) || { echo 'Неверный TCP-порт' >&2; exit 2; }
export RNIMU_PROJECT_ROOT="$root" RNIMU_DATA="$data" PYTHONDONTWRITEBYTECODE=1
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 OPENCV_FOR_THREADS_NUM=1
export PYTHONPATH="$root/service"
if [[ ${CODESPACES:-false} == true ]]; then
    domain=${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}
    export RNIMU_TELEGRAM_CLIENT_ID="${RNIMU_TELEGRAM_CLIENT_ID:-9124928572}"
    export RNIMU_PUBLIC_ORIGIN="https://${CODESPACE_NAME:?}-$port.$domain" RNIMU_COOKIE_SECURE=1
elif [[ ${RNIMU_PUBLIC_ENROLLMENT:-0} == 1 ]]; then
    : "${RNIMU_PUBLIC_ORIGIN:?Для публичного входа задайте HTTPS-адрес API}"
    export RNIMU_TELEGRAM_CLIENT_ID="${RNIMU_TELEGRAM_CLIENT_ID:-9124928572}" RNIMU_COOKIE_SECURE=1
else
    export RNIMU_PUBLIC_ORIGIN="http://127.0.0.1:$port" RNIMU_COOKIE_SECURE=0
fi
# Acquire before detaching, then pass the lock to Uvicorn so parallel starts share a service.
exec 9>"$data/server.lock"
server_pid=
if flock -n 9; then
    nohup "$venv/bin/python" -m uvicorn pilot_app:create_app \
        --factory --app-dir "$root/scripts" --host 127.0.0.1 --port "$port" --workers 1 \
        --no-access-log --no-proxy-headers 8>&- 9>&9 </dev/null >>"$data/server.log" 2>&1 &
    server_pid=$!
    printf '%s\n' "$server_pid" >"$data/server.pid"
fi
exec 9>&-
flock -u 8
exec 8>&-
for ((i=0;i<60;i++)); do
    if [[ -n "$server_pid" ]] && ! kill -0 "$server_pid" 2>/dev/null; then break; fi
    if curl --noproxy 127.0.0.1 -fsS --max-time 2 "http://127.0.0.1:$port/api/health" 2>/dev/null | \
        "$venv/bin/python" -c '
import json, os, sys
health = json.load(sys.stdin)
expected = os.environ.get("RNIMU_PUBLIC_ENROLLMENT") == "1"
ready = health.get("ready") is True and (health.get("public_enrollment") is True) == expected
sys.exit(not ready)
' 2>/dev/null; then
        if [[ ${RNIMU_PUBLIC_ENROLLMENT:-0} == 1 ]]; then
            printf 'API атласа готов: %s\n' "$RNIMU_PUBLIC_ORIGIN"
        else
            printf 'Атлас готов: %s/atlas\n' "$RNIMU_PUBLIC_ORIGIN"
        fi
        exit 0
    fi
    sleep 1
done
echo "Сервис не ответил. Журнал владельца: $data/server.log" >&2
exit 1
