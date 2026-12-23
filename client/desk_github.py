"""My open pull requests on GitHub, through its command line tool: https://cli.github.com"""

import asyncio
import json
import logging
import os
import subprocess
import time
from collections.abc import Collection
from datetime import datetime

from desk_data import CiState, MockData, PrState, PullRequest, clean

log = logging.getLogger("desk.github")

REFRESH_INTERVAL = 60
UNKNOWN_INTERVAL = 5  # GitHub only starts checking whether something can be merged when asked about it
UNKNOWN_RETRIES = 3
RUN_TIMEOUT = 30
KEEP_TIME = 10 * 60  # How long to show the last known ones when there's no connection

QUERY = """
query($withChecks: Boolean!) {
  viewer {
    pullRequests(first: 100, states: OPEN, orderBy: {field: UPDATED_AT, direction: DESC}) {
      nodes {
        title number url createdAt isDraft isInMergeQueue mergeable mergeStateStatus reviewDecision
        repository { name isArchived owner { login } }
        reviewRequests { totalCount }
        reviewThreads(first: 100) { nodes { isResolved } }
        commits(last: 1) { nodes { commit { committedDate statusCheckRollup {
          state
          contexts(first: 100) @include(if: $withChecks) {
            pageInfo { hasNextPage }
            nodes { ... on CheckRun { name status conclusion } ... on StatusContext { context state } }
          }
        } } } }
        timelineItems(last: 1, itemTypes: [
          REMOVED_FROM_MERGE_QUEUE_EVENT, ADDED_TO_MERGE_QUEUE_EVENT, PULL_REQUEST_COMMIT, HEAD_REF_FORCE_PUSHED_EVENT
        ]) { nodes { ... on RemovedFromMergeQueueEvent { reason } } }
        forcePushes: timelineItems(last: 1, itemTypes: [HEAD_REF_FORCE_PUSHED_EVENT]) {
          nodes { ... on HeadRefForcePushedEvent { createdAt } }
        }
      }
    }
  }
}
"""

CI_STATES = {
    "SUCCESS": CiState.SUCCESS, "FAILURE": CiState.FAILED, "ERROR": CiState.FAILED,
    "PENDING": CiState.RUNNING, "EXPECTED": CiState.RUNNING,
}
# Of a single check that completed, any other conclusion is a failure
PASSED_CONCLUSIONS = ("SUCCESS", "NEUTRAL", "SKIPPED")


class GithubError(Exception):
    pass


async def keep_pull_requests_updated(
    data: MockData, orgs: Collection[str] = (), excluded_checks: Collection[str] = ()
) -> None:
    """Replaces the made up pull requests, with none when there is no way to get them.

    Only has the ones in repositories of `orgs`, if there are any. These can also be users.
    The checks named in `excluded_checks` don't count for the CI state.
    """
    data.pull_requests = []
    orgs = {org.lower() for org in orgs}
    excluded_checks = {name.lower() for name in excluded_checks}
    warned = False
    last_error = ""
    updated_at = 0.0
    unknown_retries = 0
    while True:
        interval = REFRESH_INTERVAL
        try:
            nodes = await fetch(with_checks=bool(excluded_checks))
            if orgs:
                total = len(nodes)
                nodes = [node for node in nodes if node["repository"]["owner"]["login"].lower() in orgs]
                if total and not nodes and not warned:
                    warned = True
                    log.warning("none of the %d open pull requests are in %s", total, ", ".join(sorted(orgs)))
            data.pull_requests = [parse(node, excluded_checks) for node in nodes]
            updated_at = time.monotonic()
            last_error = ""
            if any(node["mergeable"] == "UNKNOWN" for node in nodes) and unknown_retries < UNKNOWN_RETRIES:
                unknown_retries += 1
                interval = UNKNOWN_INTERVAL
            else:
                unknown_retries = 0
        except (GithubError, OSError, ValueError, KeyError, TypeError) as e:
            error = str(e) or type(e).__name__
            if error != last_error:
                last_error = error
                log.warning("can't get the pull requests: %s", error)
            if time.monotonic() - updated_at > KEEP_TIME:
                data.pull_requests = []
        await asyncio.sleep(interval)


async def fetch(with_checks: bool) -> list[dict]:
    process = await asyncio.create_subprocess_exec(
        "gh", "api", "graphql", "-f", f"query={QUERY}", "-F", f"withChecks={json.dumps(with_checks)}",
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env={**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"},
    )
    try:
        output, error = await asyncio.wait_for(process.communicate(), RUN_TIMEOUT)
    except TimeoutError:
        raise GithubError("gh didn't finish in time") from None
    finally:
        if process.returncode is None:
            process.kill()
    try:
        # Also when it fails there may be a part of them, for example without an organization that needs to sign in again
        nodes = json.loads(output)["data"]["viewer"]["pullRequests"]["nodes"]
    except (ValueError, KeyError, TypeError):
        message = error.decode(errors="replace").strip() or "unexpected output of gh"
        raise GithubError(message.splitlines()[0]) from None
    return [node for node in nodes if node is not None and not node["repository"]["isArchived"]]


def parse(node: dict, excluded_checks: Collection[str] = ()) -> PullRequest:
    return PullRequest(
        title=clean(node["title"]), repo=node["repository"]["name"], number=node["number"], url=node["url"],
        ci=ci_of(node, excluded_checks), state=state_of(node), pushed=pushed_at(node),
    )


def ci_of(node: dict, excluded_checks: Collection[str]) -> CiState:
    """The state that GitHub gives to all of the checks together, or the one without `excluded_checks` (in lowercase)."""
    commits = node["commits"]["nodes"]
    rollup = commits[0]["commit"]["statusCheckRollup"] if commits else None
    if rollup is None:
        return CiState.NONE
    state = CI_STATES.get(rollup["state"], CiState.NONE)
    # When there are more checks than what we got, one of the others may be why it isn't successful
    if not excluded_checks or rollup["contexts"]["pageInfo"]["hasNextPage"]:
        return state
    checks = [check for check in rollup["contexts"]["nodes"] if check]
    counted = [check for check in checks if (check.get("name") or check.get("context") or "").lower() not in excluded_checks]
    if len(counted) == len(checks):
        return state
    states = {check_state(check) for check in counted}
    return next((state for state in (CiState.FAILED, CiState.RUNNING, CiState.SUCCESS) if state in states), CiState.NONE)


def check_state(check: dict) -> CiState:
    """There are two kinds: check runs, like the jobs of GitHub Actions, and commit statuses, which only have a state."""
    if "context" in check:
        return CI_STATES.get(check["state"], CiState.NONE)
    if check["status"] != "COMPLETED":
        return CiState.RUNNING
    return CiState.SUCCESS if check["conclusion"] in PASSED_CONCLUSIONS else CiState.FAILED


def pushed_at(node: dict) -> datetime:
    """GitHub only has the time of force pushes, for other ones the closest is when the last commit was made."""
    times = [item["createdAt"] for item in node["forcePushes"]["nodes"] if item]
    times += [item["commit"]["committedDate"] for item in node["commits"]["nodes"]]
    latest = max(map(datetime.fromisoformat, times or [node["createdAt"]]))
    return latest.astimezone().replace(tzinfo=None)


def state_of(node: dict) -> PrState:
    """The first thing that has to happen before it can be merged."""
    if node["isInMergeQueue"]:
        return PrState.MERGE_QUEUE
    if node["isDraft"]:
        return PrState.DRAFT
    # Only if nothing was pushed since then
    reason = next((item.get("reason") for item in node["timelineItems"]["nodes"] if item), None)
    if reason not in (None, "manual", "merged"):
        return PrState.MERGE_QUEUE_FAILED
    if node["mergeable"] == "CONFLICTING":
        return PrState.CONFLICTS
    if node["reviewDecision"] == "CHANGES_REQUESTED":
        return PrState.CHANGES_REQUESTED
    if any(not thread["isResolved"] for thread in node["reviewThreads"]["nodes"]):
        return PrState.CONVERSATIONS
    if node["mergeStateStatus"] in ("CLEAN", "HAS_HOOKS", "UNSTABLE"):
        return PrState.MERGEABLE
    if node["reviewDecision"] == "APPROVED":
        return PrState.APPROVED
    if node["reviewDecision"] == "REVIEW_REQUIRED" or node["reviewRequests"]["totalCount"]:
        return PrState.WAITING_REVIEW
    return PrState.OPEN
