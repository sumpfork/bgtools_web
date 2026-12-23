#!/bin/bash

set -ex

if [ -z "$1" ]
  then
    echo "No stage argument supplied"
    exit 1
fi
stage="$1"

# assume config is via region/profile set
if [ -z "$AWS_REGION" ] || [ -z "$AWS_PROFILE" ];
  then
    echo "Need both AWS_PROFILE and AWS_REGION set"
    exit 1
fi

# The GitHub deployment record points at HEAD, so prod must be deployed from a pushed, clean commit
if [ "$stage" = "prod" ]; then
  git diff --quiet HEAD || { echo "Uncommitted changes, refusing prod deploy"; exit 1; }
  git fetch -q origin
  git merge-base --is-ancestor HEAD origin/main || { echo "HEAD is not on origin/main, refusing prod deploy"; exit 1; }
fi

sha=$(git rev-parse HEAD)
domdiv_version=$(sed -n '/^name = "domdiv"$/{n;s/^version = "\(.*\)"$/\1/p;}' assets/lambda/uv.lock)
web_env=$([ "$stage" = "prod" ] && echo "web" || echo "web-$stage")

create_deployment() {  # create_deployment <repo> <ref> <environment> <description>
  printf '{"ref":"%s","environment":"%s","auto_merge":false,"required_contexts":[],"description":"%s"}' "$2" "$3" "$4" \
    | gh api "repos/sumpfork/$1/deployments" --input - --jq .id
}

# Record the deployed domdiv release in dominiontabs too (fails early if the pinned version has no tag)
domdiv_dep_id=$(create_deployment dominiontabs "v$domdiv_version" "$web_env" "bgtools_web ${sha:0:7}")
dep_id=$(create_deployment bgtools_web "$sha" "$stage" "domdiv $domdiv_version")

mark() {  # mark <state>
  gh api "repos/sumpfork/bgtools_web/deployments/$dep_id/statuses" -f state="$1" >/dev/null
  gh api "repos/sumpfork/dominiontabs/deployments/$domdiv_dep_id/statuses" -f state="$1" >/dev/null
}
trap 'mark failure' ERR

cp "${stage}_config.yaml" config.yaml

npx "aws-cdk@^2.1032.0" deploy

mark success
