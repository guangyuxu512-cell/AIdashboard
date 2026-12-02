#!/usr/bin/env bash
# Sourced by the release script. Only PC content-hashed build assets live here.
# Metadata/index.html/API data never enter the public directory.

pc_assets_import() (
    set -euo pipefail
    local store="$1" sha="$2" source="$3" file relative destination release_file
    [[ "$store" == /* && "$sha" =~ ^[0-9a-f]{40}$ && -d "$source" ]]
    install -d -m 0755 "$store/releases/$sha/assets" "$store/public/assets"
    while IFS= read -r -d '' file; do
        relative="${file#"$source/"}"
        # Vite-generated hashed JS/CSS and their font/image dependencies only.
        # Exclude sourcemaps, HTML, dotfiles, symlinks and arbitrary runtime data.
        [[ "$relative" =~ ^([A-Za-z0-9_-]+/)*[^./][^/]*-[A-Za-z0-9_-]{8,}\.(js|mjs|css|woff2?|ttf|otf|png|jpe?g|gif|svg|webp|avif|ico)$ ]] || continue
        destination="$store/public/assets/$relative"
        [[ ! -L "$destination" ]] || { echo "Symlinked PC public asset: $relative" >&2; exit 1; }
        if [[ -f "$destination" ]] && ! cmp -s -- "$file" "$destination"; then
            echo "PC asset name collision: $relative" >&2
            exit 1
        fi
        release_file="$store/releases/$sha/assets/$relative"
        [[ ! -L "$release_file" ]] || { echo "Symlinked PC release asset: $relative" >&2; exit 1; }
        if [[ -e "$release_file" ]]; then
            cmp -s -- "$file" "$release_file" || { echo "PC release asset collision: $relative" >&2; exit 1; }
        else
            # This file is not public until the hard link below is created.
            install -D -m 0644 "$file" "$release_file"
        fi
        if [[ ! -f "$destination" ]]; then
            install -d -m 0755 "$(dirname "$destination")"
            # A hard link exposes completed bytes atomically without moving a file.
            if ! ln -- "$release_file" "$destination"; then
                if [[ ! -f "$destination" ]] || ! cmp -s -- "$file" "$destination"; then
                    echo "Unable to publish PC asset atomically: $relative" >&2
                    exit 1
                fi
            fi
        fi
    done < <(find "$source" -type f -print0)
    if [[ -z "$(find "$store/releases/$sha/assets" -type f -name '*.js' -print -quit)" ]]; then
        echo "Release $sha has no retained PC JavaScript assets" >&2
        exit 1
    fi
)

pc_assets_capture_image() (
    set -euo pipefail
    local store="$1" sha="$2" image="$3" attempt_sha="$4" temporary container="" manifest
    [[ "$store" == /* && "$sha" =~ ^[0-9a-f]{40}$ && "$attempt_sha" =~ ^[0-9a-f]{40}$ ]]
    install -d -m 0755 "$store"
    manifest="$store/.cleanup-pending-$attempt_sha"
    temporary="$(mktemp -d "$store/.capture-${attempt_sha:0:12}-${sha:0:12}-XXXXXXXX")"
    printf 'directory\t%s\n' "$temporary" >> "$manifest"
    # Never start the export container or read its env/logs.
    container="$(docker create --label com.siyu.pc-asset-export=true --label "com.siyu.pc-asset-release=$attempt_sha" "$image")"
    printf 'container\t%s\n' "$container" >> "$manifest"
    docker cp "$container:/usr/share/nginx/html/assets/." "$temporary/"
    pc_assets_import "$store" "$sha" "$temporary"
)

pc_assets_activate() (
    set -euo pipefail
    local store="$1" current="$2" previous="${3:-}" now="${4:-$(date +%s)}"
    local release sha retired generation retired_generation
    [[ "$store" == /* && "$current" =~ ^[0-9a-f]{40}$ ]]
    [[ -z "$previous" || "$previous" =~ ^[0-9a-f]{40}$ ]]
    [[ "$now" =~ ^[0-9]+$ && -d "$store/releases/$current/assets" ]]
    for release in "$store"/releases/*; do
        [[ -d "$release" && ! -L "$release" ]] || continue
        sha="$(basename "$release")"
        [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || continue
        generation=0
        if [[ -f "$release/activation-generation" ]]; then
            generation="$(<"$release/activation-generation")"
            [[ "$generation" =~ ^[0-9]+$ ]] || return 1
        fi
        if [[ "$sha" == "$current" ]]; then
            # Preserve numeric retired-at for rollback to an older release.
            printf '%s\n' "$((generation + 1))" > "$release/activation-generation"
            continue
        fi
        retired_generation=''
        if [[ -f "$release/retired-generation" ]]; then
            retired_generation="$(<"$release/retired-generation")"
            [[ "$retired_generation" =~ ^[0-9]+$ ]] || return 1
        fi
        # Existing releases without generation metadata keep their original
        # retirement timestamp until an actual reactivation occurs.
        if [[ -f "$release/retired-at" && -z "$retired_generation" && "$generation" == 0 ]]; then
            printf '0\n' > "$release/retired-generation"
        elif [[ ! -f "$release/retired-at" || "$retired_generation" != "$generation" ]]; then
            printf '%s\n' "$now" > "$release/retired-at"
            printf '%s\n' "$generation" > "$release/retired-generation"
        fi
        retired="$(<"$release/retired-at")"
        [[ "$retired" =~ ^[0-9]+$ ]] || return 1
    done
)
