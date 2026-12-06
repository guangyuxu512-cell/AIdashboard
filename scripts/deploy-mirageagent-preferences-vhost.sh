#!/usr/bin/env bash
set -euo pipefail

# This vhost is managed separately from control-center-production.conf.
# Only the previously verified vhost is eligible for this one-time upgrade.
candidate="${1:?candidate vhost path required}"
expected="${2:?candidate SHA-256 required}"
root=/opt/ecommerce-control-center/production
target=/www/server/panel/vhost/nginx/zz-mirgeagent.conf
old_sha=4b498e0db93d1822ffbfa602682df433029d68aaab27da75f879914a754e1ee1

[[ "$expected" =~ ^[0-9a-f]{64}$ ]] || { echo 'Invalid candidate SHA-256' >&2; exit 2; }
[[ -f "$candidate" && ! -L "$candidate" && -f "$target" && ! -L "$target" ]] || {
    echo 'Candidate or existing vhost is missing or is a symlink' >&2; exit 2;
}
[[ "$(sha256sum "$candidate" | cut -d' ' -f1)" == "$expected" ]] || {
    echo 'Candidate hash mismatch' >&2; exit 2;
}
exec 9>"$root/.deploy.lock"
flock -n 9 || { echo 'Another deployment holds the server lock' >&2; exit 75; }
[[ -f "$candidate" && ! -L "$candidate" && -f "$target" && ! -L "$target" &&
   "$(sha256sum "$candidate" | cut -d' ' -f1)" == "$expected" ]] || {
    echo 'Candidate or existing vhost changed while waiting for the lock' >&2; exit 2;
}
current="$(sha256sum "$target" | cut -d' ' -f1)"
if [[ "$current" == "$expected" ]]; then
    if ! nginx -t; then echo 'Existing vhost failed nginx validation' >&2; exit 1; fi
    if ! nginx -s reload; then echo 'Existing vhost reload failed' >&2; exit 1; fi
    echo 'MirageAgent vhost already matches and was reloaded'
    exit 0
fi
[[ "$current" == "$old_sha" ]] || { echo 'Existing vhost changed; refusing replacement' >&2; exit 2; }
backup="$root/backups/mirageagent-vhost-before-preferences-$expected.conf"
if [[ -e "$backup" ]]; then
    [[ -f "$backup" && ! -L "$backup" && "$(sha256sum "$backup" | cut -d' ' -f1)" == "$old_sha" ]] || {
        echo 'Existing backup does not match; refusing replacement' >&2; exit 2;
    }
else
    install -m 0600 "$target" "$backup"
fi
[[ "$(sha256sum "$backup" | cut -d' ' -f1)" == "$old_sha" ]] || { echo 'Backup verification failed' >&2; exit 2; }

if install -m 0644 "$candidate" "$target" && nginx -t && nginx -s reload; then
    echo "MirageAgent vhost installed; previous config preserved at $backup"
    exit 0
fi
echo 'MirageAgent vhost update failed; restoring previous config' >&2
if ! install -m 0644 "$backup" "$target"; then
    echo 'Previous vhost restore failed' >&2
    exit 1
fi
if ! nginx -t; then
    echo 'Restored vhost failed nginx validation' >&2
    exit 1
fi
if ! nginx -s reload; then
    echo 'Restored vhost reload failed' >&2
    exit 1
fi
echo 'Previous vhost restored' >&2
exit 1
