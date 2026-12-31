#!/usr/bin/env bash
# Share the image between disposable jobs. Never run scripts from the selected branch on the host.
set -euo pipefail
umask 077
fail() { echo "$1" >&2; exit 1; }
tmp=$(mktemp -d "$RUNNER_TEMP/image.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT

# Reuse the workflow token only for this repository's own benchmark package.
token=${PACKAGE_TOKEN:-}
unset PACKAGE_TOKEN
package=ghcr.io/$(printf '%s' "${GITHUB_REPOSITORY:-}" | tr '[:upper:]' '[:lower:]')-benchmark
repository=${CI_IMAGE_REPOSITORY:-$package}
if [[ $1 == pull && -z ${BUILT_DIGEST:-} ]]; then
    repository=${IMAGE%@*}
    BUILT_DIGEST=${IMAGE##*@}
fi
if [[ $repository == "$package" && -z ${CI_IMAGE_REPOSITORY:-} ]]; then
    export DOCKER_CONFIG="$tmp/auth"
    mkdir "$DOCKER_CONFIG"
    printf '%s' "${token:?Missing package token}" | docker login ghcr.io -u "$GITHUB_ACTOR" --password-stdin >/dev/null
fi
unset token

if [[ $1 == pull ]]; then
    [[ $repository =~ ^[a-z0-9][a-z0-9./:_-]*$ ]] || fail "Invalid pull repository"
    [[ $BUILT_DIGEST =~ ^sha256:[a-f0-9]{64}$ ]] || fail "Missing or invalid build digest"
    docker pull --platform linux/amd64 "$repository@$BUILT_DIGEST" >/dev/null
    printf '%s@%s\n' "$repository" "$BUILT_DIGEST"
    exit 0
fi

[[ $repository =~ ^[a-z0-9][a-z0-9.-]*(:[0-9]+)?/[a-z0-9][a-z0-9._/-]*$ ]] || fail "Invalid image repository"
[[ $1 == build && $GITHUB_REF == "refs/heads/$DEFAULT_BRANCH" ]] || fail "Run branch builds from the default branch"
[[ -z ${IMAGE:-} ]] || fail "Choose either source_branch or image"
ref="refs/heads/${SOURCE_BRANCH:?Missing source branch}"
git check-ref-format "$ref" || fail "Invalid source branch"
git fetch --quiet --no-tags --depth=1 origin "$ref"
commit=$(git rev-parse --verify 'FETCH_HEAD^{commit}')
echo "Benchmark source $commit"

# Pick one tracked recipe. The repository's root Dockerfile serves a different purpose.
file=${DOCKERFILE:-}
if [[ -z $file ]]; then
    file=$(git ls-tree -r --name-only "$commit" -- deploy/ | awk -F/ 'NF == 3 && $3 == "Dockerfile"')
fi
[[ $file =~ ^deploy/[A-Za-z0-9][A-Za-z0-9._-]*/Dockerfile$ ]] ||
    fail "Select one deploy/<track>/Dockerfile from the source branch"
[[ $(git ls-tree "$commit" -- "$file") == '100644 blob '* ]] || fail "Expected a tracked Dockerfile"
key=$(printf '%s' "$file" | sha256sum | cut -d' ' -f1)
tag="$repository:$commit-$key"
if docker buildx imagetools inspect "$tag" >"$tmp/manifest" 2>"$tmp/error"; then
    digest=$(awk '$1 == "Digest:" {print $2; exit}' "$tmp/manifest")
    echo "Reusing cached benchmark image"
else
    grep -Eiq 'manifest unknown|not found|404' "$tmp/error" ||
        fail "Cannot inspect the image cache. Check registry access."
    # No registry credentials, checkout metadata or workflow files outside the commit enter the build.
    mkdir "$tmp/clean"
    if ! git -c tar.umask=0022 archive "$commit" |
        DOCKER_CONFIG="$tmp/clean" docker build --platform linux/amd64 \
            --build-arg "WEBSTONE_COMMIT=$commit" -f "$file" -t "$tag" - >"$tmp/build" 2>&1; then
        fail "Image build failed. Reproduce with git archive and the selected Dockerfile."
    fi
    docker push "$tag" >"$tmp/push"
    digest=$(awk '$2 == "digest:" {print $3}' "$tmp/push")
fi
[[ $digest =~ ^sha256:[a-f0-9]{64}$ ]] || fail "Cannot pin the benchmark image"
echo "Benchmark digest $digest"
if [[ $repository == "$package" ]]; then echo "Repeat with image=$repository@$digest"; fi
printf 'digest=%s\n' "$digest" >> "$GITHUB_OUTPUT"
