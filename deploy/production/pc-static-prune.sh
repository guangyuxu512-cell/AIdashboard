#!/usr/bin/env bash
# Invoke only as a separate maintenance operation, never during deployment.
pc_assets_prune() (
    set -euo pipefail
    local store="$1" current="$2" previous="${3:-}" now="${4:-$(date +%s)}"
    local release sha retired file relative needed other
    [[ "$store" == /* && ! -L "$store" && "$current" =~ ^[0-9a-f]{40}$ ]]
    [[ -z "$previous" || "$previous" =~ ^[0-9a-f]{40}$ ]]
    [[ "$now" =~ ^[0-9]+$ && -d "$store/releases/$current/assets" ]]
    for release in "$store"/releases/*; do
        [[ -d "$release" && ! -L "$release" ]] || continue
        sha="$(basename "$release")"
        [[ "$sha" =~ ^[0-9a-f]{40}$ && "$sha" != "$current" && "$sha" != "$previous" ]] || continue
        [[ -f "$release/retired-at" && ! -L "$release/retired-at" ]] || continue
        retired="$(<"$release/retired-at")"
        [[ "$retired" =~ ^[0-9]+$ ]] || continue
        if (( now >= retired && now - retired >= 604800 )); then
            rm -rf -- "$release"
        fi
    done
    # A hash shared with any retained release remains available.
    while IFS= read -r -d '' file; do
        relative="${file#"$store/public/assets/"}"
        needed=false
        for other in "$store"/releases/*/assets; do
            if [[ -f "$other/$relative" ]]; then needed=true; break; fi
        done
        if [[ "$needed" == false ]]; then rm -- "$file"; fi
    done < <(find "$store/public/assets" -type f -print0)
)
