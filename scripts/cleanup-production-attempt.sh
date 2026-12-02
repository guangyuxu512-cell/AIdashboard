#!/usr/bin/env bash
# Explicitly separate cleanup of one known deployment attempt from deployment.
set -euo pipefail
root="${1:?production root required}"
release_sha="${2:?release SHA required}"
attempt="${3:?attempt identifier required}"
archive_digest="${4:?archive SHA-256 required}"
script_digest="${5:?script SHA-256 required}"
[[ "$root" == /opt/ecommerce-control-center/production && ! -L "$root" ]]
[[ "$release_sha" =~ ^[0-9a-f]{40}$ && "$attempt" =~ ^local-[0-9a-f]{32}$ ]]
[[ "$archive_digest" =~ ^[0-9a-f]{64}$ && "$script_digest" =~ ^[0-9a-f]{64}$ ]]
[[ "$(realpath -e -- "$root")" == "$root" ]]
exec 9>"$root/.deploy.lock"
flock -n 9 || { echo 'Production deployment is active; cleanup postponed' >&2; exit 75; }

archive="/tmp/control-center-production-$release_sha-$attempt.tar.gz"
script="/tmp/control-center-production-deploy-$release_sha-$attempt.sh"
store="$root/pc-static-assets"
manifest="$store/.cleanup-pending-$release_sha"
for item in "$archive" "$script"; do
    [[ ! -L "$item" ]] || { echo 'Refusing symlinked temporary file' >&2; exit 2; }
done
if [[ -e "$archive" ]]; then [[ "$(sha256sum "$archive" | cut -d' ' -f1)" == "$archive_digest" ]]; fi
if [[ -e "$script" ]]; then [[ "$(sha256sum "$script" | cut -d' ' -f1)" == "$script_digest" ]]; fi

if [[ -e "$manifest" ]]; then
    [[ ! -L "$store" && ! -L "$manifest" && "$(realpath -e -- "$store")" == "$store" ]]
    # Validate every target before removing any of them.
    while IFS=$'\t' read -r kind value extra; do
        [[ -n "$value" && -z "${extra:-}" ]]
        case "$kind" in
            directory)
                name="${value##*/}"
                [[ "${value%/*}" == "$store" && "$name" == ".capture-${release_sha:0:12}-"* ]]
                [[ "$name" =~ ^[.]capture-[0-9a-f]{12}-[0-9a-f]{12}-[A-Za-z0-9]{8}$ ]]
                [[ ! -L "$value" ]]
                if [[ -e "$value" ]]; then [[ -d "$value" && "$(realpath -e -- "$value")" == "$value" ]]; fi
                ;;
            container)
                [[ "$value" =~ ^[0-9a-f]{64}$ ]]
                docker info >/dev/null
                if docker inspect "$value" >/dev/null 2>&1; then
                    [[ "$(docker inspect --format '{{ index .Config.Labels "com.siyu.pc-asset-export" }}|{{ index .Config.Labels "com.siyu.pc-asset-release" }}|{{.State.Running}}' "$value")" == "true|$release_sha|false" ]]
                fi
                ;;
            *) echo 'Unrecognized cleanup manifest entry' >&2; exit 2 ;;
        esac
    done < "$manifest"
    while IFS=$'\t' read -r kind value extra; do
        case "$kind" in
            directory) if [[ -e "$value" ]]; then rm -rf -- "$value"; fi ;;
            container) if docker inspect "$value" >/dev/null 2>&1; then docker rm "$value" >/dev/null; fi ;;
        esac
    done < "$manifest"
    rm -f -- "$manifest"
fi
if [[ -e "$archive" ]]; then rm -f -- "$archive"; fi
if [[ -e "$script" ]]; then rm -f -- "$script"; fi
echo 'Verified temporary deployment artifacts cleaned'
