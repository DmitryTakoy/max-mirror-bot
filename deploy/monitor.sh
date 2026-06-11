#!/usr/bin/env bash
# Every 5 minutes: check the API and containers; alert the admin in MAX and
# try to self-heal via `docker compose up -d`. Alerts are deduplicated for an hour.
set -uo pipefail

PROJECT_DIR="/root/max-mirror-bot"
STATE_FILE="/tmp/max-mirror-monitor.last-alert"
ALERT_COOLDOWN=3600

cd "$PROJECT_DIR"
source <(grep -E '^(MAX_BOT_TOKEN|ADMIN_MAX_USER_ID)=' .env | sed 's/^/export /')

problems=()

code=$(curl -s -m 10 -o /dev/null -w '%{http_code}' https://max.laundrymoscow.ru/health || echo 000)
[ "$code" != "200" ] && problems+=("API /health: HTTP $code")

for svc in app db tg-worker; do
    state=$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' \
        "max-mirror-bot-${svc}-1" 2>/dev/null || echo "missing")
    case "$state" in
        "running healthy"|"running") ;;
        *) problems+=("container $svc: $state") ;;
    esac
done

if [ ${#problems[@]} -eq 0 ]; then
    rm -f "$STATE_FILE"
    exit 0
fi

docker compose up -d >/dev/null 2>&1

now=$(date +%s)
last=$(cat "$STATE_FILE" 2>/dev/null || echo 0)
if [ $((now - last)) -lt $ALERT_COOLDOWN ]; then
    exit 0
fi

text="MAX Mirror Bot: проблема на сервере
$(printf -- '- %s\n' "${problems[@]}")
Выполнен docker compose up -d."

curl -s -m 10 -X POST "https://platform-api.max.ru/messages?user_id=${ADMIN_MAX_USER_ID}" \
    -H "Authorization: ${MAX_BOT_TOKEN}" \
    -H "Content-Type: application/json" \
    -d "$(python3 -c 'import json,sys; print(json.dumps({"text": sys.argv[1]}))' "$text")" \
    >/dev/null && echo "$now" > "$STATE_FILE"
