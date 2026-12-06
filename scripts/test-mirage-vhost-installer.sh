#!/usr/bin/env bash
set -euo pipefail

source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
test_root="$(mktemp -d)"
mkdir -p "$test_root/production/backups" "$test_root/vhost" "$test_root/bin"
printf 'old vhost\n' > "$test_root/old.conf"
printf 'new vhost\n' > "$test_root/new.conf"
old_sha="$(sha256sum "$test_root/old.conf" | cut -d' ' -f1)"
new_sha="$(sha256sum "$test_root/new.conf" | cut -d' ' -f1)"
sed \
    -e "s|root=/opt/ecommerce-control-center/production|root=$test_root/production|" \
    -e "s|target=/www/server/panel/vhost/nginx/zz-mirgeagent.conf|target=$test_root/vhost/target.conf|" \
    -e "s|old_sha=4b498e0db93d1822ffbfa602682df433029d68aaab27da75f879914a754e1ee1|old_sha=$old_sha|" \
    "$source_root/scripts/deploy-mirageagent-preferences-vhost.sh" > "$test_root/installer.sh"
cat > "$test_root/bin/nginx" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >> "$NGINX_CALLS"
case "$NGINX_MODE:$*" in
    fail-test:-t)
        if [[ "$(wc -l < "$NGINX_CALLS")" == 1 ]]; then exit 1; fi ;;
    fail-reload:-s\ reload)
        if [[ "$(wc -l < "$NGINX_CALLS")" == 2 ]]; then exit 1; fi ;;
esac
EOF
chmod +x "$test_root/bin/nginx"
export PATH="$test_root/bin:$PATH" NGINX_CALLS="$test_root/calls"
target="$test_root/vhost/target.conf"
install -m 0644 "$test_root/old.conf" "$target"
export NGINX_MODE=success
: > "$NGINX_CALLS"
bash "$test_root/installer.sh" "$test_root/new.conf" "$new_sha"
[[ "$(sha256sum "$target" | cut -d' ' -f1)" == "$new_sha" ]]
bash "$test_root/installer.sh" "$test_root/new.conf" "$new_sha"
[[ "$(sha256sum "$test_root/production/backups/mirageagent-vhost-before-preferences-$new_sha.conf" | cut -d' ' -f1)" == "$old_sha" ]]
for mode in fail-test fail-reload; do
    : > "$NGINX_CALLS"
    export NGINX_MODE="$mode"
    if bash "$test_root/installer.sh" "$test_root/new.conf" "$new_sha"; then
        echo "Unexpected idempotent success for $mode" >&2; exit 1
    fi
    [[ "$(sha256sum "$target" | cut -d' ' -f1)" == "$new_sha" ]]
done

for mode in fail-test fail-reload; do
    install -m 0644 "$test_root/old.conf" "$target"
    : > "$NGINX_CALLS"
    export NGINX_MODE="$mode"
    if bash "$test_root/installer.sh" "$test_root/new.conf" "$new_sha"; then
        echo "Unexpected success for $mode" >&2; exit 1
    fi
    [[ "$(sha256sum "$target" | cut -d' ' -f1)" == "$old_sha" ]]
    [[ "$(tail -n 1 "$NGINX_CALLS")" == '-s reload' ]]
done

printf 'custom vhost\n' > "$target"
custom_sha="$(sha256sum "$target" | cut -d' ' -f1)"
export NGINX_MODE=success
if bash "$test_root/installer.sh" "$test_root/new.conf" "$new_sha"; then
    echo 'Unexpected success for changed vhost' >&2; exit 1
fi
[[ "$(sha256sum "$target" | cut -d' ' -f1)" == "$custom_sha" ]]
if bash "$test_root/installer.sh" "$test_root/new.conf" "$old_sha"; then
    echo 'Unexpected success for incorrect candidate hash' >&2; exit 1
fi
echo "PASS: installer success, idempotence, failed test/reload restoration and drift rejection; retained $test_root"
