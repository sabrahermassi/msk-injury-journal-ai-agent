"""The CI check "PR issue link": a pull request is linked to an issue, or says why not.

The description is read from GitHub's event file, never put into a shell command: anyone can write it."""

import json
import os
import re
import sys
import time
import urllib.request

API = "https://api.github.com/graphql"
CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?):?\s+#\d+", re.IGNORECASE)
NOT_LINKED = re.compile(r"^Not linked:[ \t]*\S", re.IGNORECASE | re.MULTILINE)
QUERY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) { closingIssuesReferences { totalCount } } } }"""
HELP = ('This pull request is linked to no issue. Write "Closes #<number>" in its description. '
        'If it has no issue, or must not close it, write a line "Not linked: <why>".')


def passes(body: str, base: str, default_branch: str, linked: int) -> bool:
    """GitHub links "Closes #1" only when the base is the default branch, so a stacked PR is judged by its words."""
    if linked or NOT_LINKED.search(body):
        return True
    return base != default_branch and bool(CLOSES.search(body))


def linked_issues(repository: str, number: int) -> int:
    owner, name = repository.split("/")
    query = {"query": QUERY, "variables": {"owner": owner, "name": name, "number": number}}
    token = os.environ["GH_TOKEN"]  # noqa: TID251 - set by the workflow
    request = urllib.request.Request(API, data=json.dumps(query).encode(), headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=30) as reply:
        answer = json.load(reply)
    return int(answer["data"]["repository"]["pullRequest"]["closingIssuesReferences"]["totalCount"])


def main() -> None:
    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as file:  # noqa: TID251 - set by GitHub Actions
        event = json.load(file)
    pull = event["pull_request"]
    body, base = pull["body"] or "", pull["base"]["ref"]
    default_branch = event["repository"]["default_branch"]
    for attempt in range(3):  # GitHub can take a few seconds to make the link after an edit
        if passes(body, base, default_branch, linked_issues(event["repository"]["full_name"], pull["number"])):
            return
        if attempt < 2:
            time.sleep(5)
    sys.exit(HELP)


if __name__ == "__main__":
    main()
