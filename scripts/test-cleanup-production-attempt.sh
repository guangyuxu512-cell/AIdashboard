#!/usr/bin/env bash
set -euo pipefail
repository_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
root=/opt/ecommerce-control-center/production
test_root="$(mktemp -d)"
created=false
lock_holder=''
cleanup_fixture() {
    if [[ -n "$lock_holder" ]]; then touch "$test_root/unlock"; wait "$lock_holder" || true; fi
    if [[ "$created" == true && -f "$root/.cleanup-fixture" ]]; then sudo rm -rf -- "$root"; fi
    rm -rf -- "$test_root"
}
trap cleanup_fixture EXIT
[[ ! -e "$root" ]] || { echo 'Refusing to use an existing production root' >&2; exit 1; }
sudo install -d -m 0750 "$root/pc-static-assets" "$root/releases"
sudo chown "$(id -u):$(id -g)" "$root" "$root/pc-static-assets" "$root/releases"
touch "$root/.cleanup-fixture"
created=true

sha=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
attempt=local-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
container=cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc
archive="/tmp/control-center-production-$sha-$attempt.tar.gz"
remote_script="/tmp/control-center-production-deploy-$sha-$attempt.sh"
[[ ! -e "$archive" && ! -e "$remote_script" ]]
printf 'archive fixture\n' > "$archive"
printf 'script fixture\n' > "$remote_script"
archive_digest="$(sha256sum "$archive" | cut -d' ' -f1)"
script_digest="$(sha256sum "$remote_script" | cut -d' ' -f1)"
store="$root/pc-static-assets"
capture="$store/.capture-aaaaaaaaaaaa-aaaaaaaaaaaa-AbCd1234"
manifest="$store/.cleanup-pending-$sha"
mkdir -p "$capture" "$root/releases/$sha"
touch "$capture/fixture" "$root/releases/$sha/active-marker"
ln -s "$root/releases/$sha" "$root/current"
mkdir "$test_root/bin"
cat > "$test_root/bin/docker" <<'EOF'
#!/usr/bin/env bash
case "$1" in
    info) exit 0 ;;
    inspect) if [[ "${2:-}" == --format ]]; then printf 'true|aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa|false\n'; fi ;;
    rm) printf '%s\n' "$2" >> "$TEST_REMOVED_CONTAINERS" ;;
    *) exit 99 ;;
esac
EOF
chmod 0700 "$test_root/bin/docker"
export TEST_REMOVED_CONTAINERS="$test_root/removed"
export PATH="$test_root/bin:$PATH"
cleanup="$repository_root/scripts/cleanup-production-attempt.sh"
printf 'directory\t%s\ncontainer\t%s\n' "$capture" "$container" > "$manifest"

if bash "$cleanup" "$root" "$sha" "$attempt" "$(printf '%064d' 0)" "$script_digest" >/dev/null 2>&1; then
    echo 'Wrong checksum was accepted' >&2; exit 1
fi
[[ -f "$archive" && -f "$remote_script" && -f "$capture/fixture" && -f "$manifest" ]]
printf 'directory\t%s\n' "$test_root" > "$manifest"
if bash "$cleanup" "$root" "$sha" "$attempt" "$archive_digest" "$script_digest" >/dev/null 2>&1; then
    echo 'Out-of-root target was accepted' >&2; exit 1
fi
[[ -f "$archive" && -f "$remote_script" && -f "$capture/fixture" ]]
printf 'directory\t%s\ncontainer\t%s\n' "$capture" "$container" > "$manifest"

(
    exec 9>"$root/.deploy.lock"
    flock 9
    touch "$test_root/locked"
    while [[ ! -e "$test_root/unlock" ]]; do sleep 0.01; done
) &
lock_holder=$!
for _ in $(seq 1 100); do [[ -e "$test_root/locked" ]] && break; sleep 0.01; done
[[ -e "$test_root/locked" ]]
set +e
bash "$cleanup" "$root" "$sha" "$attempt" "$archive_digest" "$script_digest" >/dev/null 2>&1
status=$?
set -e
[[ "$status" -eq 75 && -f "$archive" && -f "$capture/fixture" ]]
touch "$test_root/unlock"
wait "$lock_holder"
lock_holder=''

bash "$cleanup" "$root" "$sha" "$attempt" "$archive_digest" "$script_digest"
[[ ! -e "$archive" && ! -e "$remote_script" && ! -e "$capture" && ! -e "$manifest" ]]
[[ -f "$root/releases/$sha/active-marker" && "$(cat "$TEST_REMOVED_CONTAINERS")" == "$container" ]]
echo 'PASS: separate cleanup protects active release, validates targets and respects deployment lock'
