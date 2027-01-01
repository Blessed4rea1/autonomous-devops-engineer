#!/usr/bin/env bash
# Release a version whose health check always fails, while asking the live service for an answer
# every two seconds. Passes only if the release is refused and every request is answered.
#   RESOURCE_GROUP=inventory-rg scripts/broken_release_drill.sh IMAGE path/to/deploy.sh
set -euo pipefail

image=${1:?"usage: broken_release_drill.sh IMAGE DEPLOY_SCRIPT"}
deploy=${2:?"usage: broken_release_drill.sh IMAGE DEPLOY_SCRIPT"}
app=${APP_NAME:-inventory}
group=${RESOURCE_GROUP:?set RESOURCE_GROUP}

live_revision() {
  az containerapp ingress traffic show --name "$app" --resource-group "$group" \
    --query "[?weight==\`100\`].revisionName | [0]" --output tsv
}
url="https://$(az containerapp show --name "$app" --resource-group "$group" \
  --query properties.configuration.ingress.fqdn --output tsv)/widget"
before=$(live_revision)
[ -n "$before" ] || { echo "Nothing is live, so there is nothing to protect." >&2; exit 1; }

# The service sleeps when idle. Wake it before counting its answers.
curl --fail --silent --show-error --retry 10 --retry-all-errors --retry-delay 3 --max-time 30 \
  --output /dev/null "$url"

answers=$(mktemp)
(while :; do
  curl --silent --max-time 10 --output /dev/null --write-out '%{http_code}\n' "$url" >> "$answers" || true
  sleep 2
done) &
users=$!
trap 'kill "$users" 2>/dev/null || true' EXIT

refused=yes
if output=$("$deploy" "$image" 2>&1); then refused=no; fi
echo "$output"
kill "$users" 2>/dev/null || true

after=$(live_revision)
total=$(wc -l < "$answers")
good=$(grep -c '^200$' "$answers" || true)
# Any failure exits with an error. Only this message shows that the health check refused it.
case "$output" in *"Users were never moved"*) ;; *) refused=no ;; esac

echo "Refused by the health check: $refused"
echo "Live before: $before. Live after: $after."
echo "Requests to the live service during the release: $total. Answered: $good."
[ "$refused" = yes ] && [ "$before" = "$after" ] && [ "$total" -gt 0 ] && [ "$good" = "$total" ]
