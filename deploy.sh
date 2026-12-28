#!/bin/bash

set -ex

if [ -z "$1" ]
  then
    echo "No stage argument supplied"
    exit 1
fi
stage="$1"
shift  # the rest goes to cdk deploy

# assume config is via region/profile set, or credentials in the environment on GitHub Actions
if [ -z "$AWS_REGION" ] || [ -z "$AWS_PROFILE$AWS_ACCESS_KEY_ID" ];
  then
    echo "Need AWS_REGION and either AWS_PROFILE or AWS_ACCESS_KEY_ID set"
    exit 1
fi

mark() { :; }

if [ "$stage" = "prod" ]; then
  # The GitHub deployment record points at HEAD, so prod must be deployed from a pushed, clean commit
  git diff --quiet HEAD || { echo "Uncommitted changes, refusing prod deploy"; exit 1; }
  git fetch -q origin
  git merge-base --is-ancestor HEAD origin/main || { echo "HEAD is not on origin/main, refusing prod deploy"; exit 1; }

  sha=$(git rev-parse HEAD)
  domdiv_version=$(sed -n '/^name = "domdiv"$/{n;s/^version = "\(.*\)"$/\1/p;}' assets/lambda/uv.lock)

  create_deployment() {  # create_deployment <repo> <ref> <environment> <description>
    printf '{"ref":"%s","environment":"%s","auto_merge":false,"required_contexts":[],"description":"%s"}' "$2" "$3" "$4" \
      | gh api "repos/sumpfork/$1/deployments" --input - --jq .id
  }

  # Record the deployed domdiv release in dominiontabs too (fails early if the pinned version has no tag)
  domdiv_dep_id=$(create_deployment dominiontabs "v$domdiv_version" web "bgtools_web ${sha:0:7}")
  # On GitHub Actions the workflow's environment already records this repo's deployment
  [ -n "$GITHUB_ACTIONS" ] || dep_id=$(create_deployment bgtools_web "$sha" prod "domdiv $domdiv_version")

  mark() {  # mark <state>
    [ -z "$dep_id" ] || gh api "repos/sumpfork/bgtools_web/deployments/$dep_id/statuses" -f state="$1" >/dev/null
    gh api "repos/sumpfork/dominiontabs/deployments/$domdiv_dep_id/statuses" -f state="$1" >/dev/null
  }
  trap 'mark failure' ERR
fi

cp "${stage}_config.yaml" config.yaml

npx --yes "aws-cdk@^2.1032.0" deploy "$@"

mark success
