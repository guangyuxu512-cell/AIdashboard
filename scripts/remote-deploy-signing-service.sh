#!/usr/bin/env bash
# Activate a reviewed immutable signing-service archive without cleaning files.
set -euo pipefail

sha="${1:?release SHA required}"
archive="${2:?release archive required}"
archive_sha="${3:?archive SHA-256 required}"
[[ "$sha" =~ ^[0-9a-f]{40}$ && "$archive_sha" =~ ^[0-9a-f]{64}$ ]] || exit 2
[[ "$archive" =~ ^/tmp/siyu-signing-[0-9a-f-]+\.tar\.gz$ ]] || exit 2
[[ "$(id -u)" == 0 ]] || { echo "root is required" >&2; exit 2; }
[[ -f "$archive" && ! -L "$archive" ]] || exit 2
actual_sha="$(sha256sum "$archive" | cut -d' ' -f1)"
[[ "$actual_sha" == "$archive_sha" ]] || { echo "archive digest mismatch" >&2; exit 2; }

root=/opt/ecommerce-control-center/production
release="$root/signing-service/releases/$sha"
domain_config=/www/server/panel/vhost/nginx/zz-control-center-domain.conf
[[ -d "$root" && -f "$domain_config" && ! -L "$domain_config" ]] || exit 2
exec 9>"$root/.deploy.lock"
flock -n 9 || { echo "another production deployment is running" >&2; exit 75; }
if [[ -e "$release" ]]; then
    [[ -f "$release/archive.sha256" && "$(cat "$release/archive.sha256")" == "$archive_sha" ]] || {
        echo "release directory already exists with different contents" >&2; exit 2;
    }
else
    install -d -m 0750 "$release"
    tar -xzf "$archive" -C "$release" --no-same-owner --no-same-permissions
    printf '%s\n' "$archive_sha" > "$release/archive.sha256"
fi
[[ -f "$release/signing_service/Dockerfile" &&
   -f "$release/deploy/production/compose.signing-service.yaml" &&
   -f "$release/deploy/production/signing-location.conf" &&
   -f "$release/deploy/production/render-signing-domain.py" ]] || exit 2

compose=(docker compose --project-name siyu-signing-service -f "$release/deploy/production/compose.signing-service.yaml")
previous_image="$(docker inspect --format '{{.Config.Image}}' siyu-signing-service-prod 2>/dev/null || true)"
export SIGNER_IMAGE_TAG="$sha"
"${compose[@]}" config -q
"${compose[@]}" build signer

rollback_service() {
    if [[ ! "$previous_image" =~ ^siyu-signing-service:([0-9a-f]{40})$ ]]; then
        echo "previous signing service image is unavailable" >&2
        return 1
    fi
    export SIGNER_IMAGE_TAG="${BASH_REMATCH[1]}"
    "${compose[@]}" up -d --no-build signer
}

report_service_rollback() {
    if ! rollback_service; then
        echo "signing service rollback failed" >&2
    fi
}

recover_gateway_and_service() {
    local reload_previous="$1"
    if ! install -m 0644 "$release/domain-config.before" "$domain_config"; then
        echo "signing gateway configuration restore failed" >&2
    elif ! nginx -t; then
        echo "restored signing gateway validation failed" >&2
    elif [[ "$reload_previous" == yes ]] && ! nginx -s reload; then
        echo "restored signing gateway reload failed" >&2
    fi
    # Gateway recovery must never prevent the independent image rollback.
    report_service_rollback
}
if ! "${compose[@]}" up -d --no-build signer; then
    echo "signing service activation failed" >&2
    report_service_rollback
    exit 1
fi

healthy=false
for _ in $(seq 1 60); do
    if [[ "$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' siyu-signing-service-prod 2>/dev/null || true)" == healthy ]] &&
       curl -fsS --max-time 3 http://127.0.0.1:18888/health >/dev/null; then
        healthy=true
        break
    fi
    sleep 1
done
if [[ "$healthy" != true ]]; then
    echo "signing service health check failed" >&2
    report_service_rollback
    exit 1
fi

if ! change="$(python3 "$release/deploy/production/render-signing-domain.py" "$domain_config" "$release")"; then
    echo "signing gateway preparation failed" >&2
    report_service_rollback
    exit 1
fi
if [[ "$change" == modified ]]; then
    if ! install -m 0644 "$release/domain-config.candidate" "$domain_config"; then
        echo "signing gateway configuration install failed" >&2
        recover_gateway_and_service no
        exit 1
    fi
    if ! nginx -t; then
        echo "signing gateway validation failed" >&2
        recover_gateway_and_service no
        exit 1
    fi
    if ! nginx -s reload; then
        echo "signing gateway reload failed" >&2
        recover_gateway_and_service yes
        exit 1
    fi
fi
echo "signing service $sha is active"
