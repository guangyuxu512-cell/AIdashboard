#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
image="${1:?production frontend image required}"
test_root="$(mktemp -d)"
container=""
finish_test() {
    if [[ -n "$container" ]]; then docker stop "$container" >/dev/null; fi
    printf 'Retained test directory: %s\nRetained stopped container: %s\n' "$test_root" "$container"
}
trap finish_test EXIT

openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=mirageagent.cn' \
    -keyout "$test_root/key.pem" -out "$test_root/cert.pem" >/dev/null 2>&1
sed \
    -e 's/listen 80;/listen 8080;/' \
    -e 's/listen 443 ssl http2;/listen 8443 ssl http2;/' \
    -e 's|/opt/ecommerce-control-center/production/acme/domains-etc/live/mirgeagent/fullchain.pem|/test/cert.pem|' \
    -e 's|/opt/ecommerce-control-center/production/acme/domains-etc/live/mirgeagent/privkey.pem|/test/key.pem|' \
    "$root/deploy/production/host-nginx-mirgeagent.conf" > "$test_root/vhost.conf"
cat > "$test_root/nginx.conf" <<'EOF'
pid /tmp/nginx.pid;
events {}
http {
    access_log off;
    include /test/vhost.conf;
    server {
        listen 127.0.0.1:18001;
        location / { default_type text/plain; return 200 "$request_method|$uri$is_args$args"; }
    }
    server { listen 127.0.0.1:18080; location / { return 200 "frontend"; } }
}
EOF
container="$(docker run -d --read-only -p 127.0.0.1::8443 \
    --tmpfs /tmp --tmpfs /var/cache/nginx --tmpfs /var/run \
    -v "$test_root:/test:ro" --entrypoint nginx "$image" -c /test/nginx.conf -g 'daemon off;')"
port="$(docker port "$container" 8443/tcp | cut -d: -f2)"
origin="https://127.0.0.1:$port"
for _ in $(seq 1 30); do
    if curl -ksS -H 'Host: mirageagent.cn' "$origin/api/v1/auth/me" >/dev/null 2>&1; then break; fi
    sleep 1
done
software='/api/v1/devices/8c5d29e7-7d64-4ea2-bc2a-caf2c175a88b/software'
for method in GET PUT; do
    test "$(curl -ksS -X "$method" -H 'Host: mirageagent.cn' "$origin$software")" = "$method|$software"
done
for method in POST DELETE PATCH; do
    test "$(curl -ksS -X "$method" -H 'Host: mirageagent.cn' -o /dev/null -w '%{http_code}' "$origin$software")" = 403
done
for path in "$software/extra" "/api/v1/devices/not-an-id/software" "/api/v1/worker/software"; do
    test "$(curl -ksS -H 'Host: mirageagent.cn' -o /dev/null -w '%{http_code}' "$origin$path")" = 404
done
pref='/api/v1/users/me/overview-preferences'
test "$(curl -ksS -H 'Host: mirageagent.cn' "$origin$pref")" = "GET|$pref"
test "$(curl -ksS -X PUT -H 'Host: mirageagent.cn' "$origin$pref")" = "PUT|$pref"
for method in POST DELETE PATCH; do
    test "$(curl -ksS -X "$method" -H 'Host: mirageagent.cn' -o /dev/null -w '%{http_code}' "$origin$pref")" = 403
done
test "$(curl -ksS -H 'Host: mirageagent.cn' -o /dev/null -w '%{http_code}' "$origin$pref/extra")" = 404
test "$(curl -ksS -H 'Host: mirageagent.cn' "$origin/api/v1/reporting/overview")" = 'GET|/api/v1/reporting/overview'
test "$(curl -ksS -H 'Host: mirageagent.cn' "$origin/api/v1/reporting/overview?view=system-activity")" = 'GET|/api/v1/reporting/overview?view=system-activity'
test "$(curl -ksS -X PUT -H 'Host: mirageagent.cn' -o /dev/null -w '%{http_code}' "$origin/api/v1/reporting/overview")" = 403
printf 'PASS: MirageAgent exact software and preference routes, methods and existing reporting boundary\n'
