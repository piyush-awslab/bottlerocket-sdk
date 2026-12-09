#!/usr/bin/env python3

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode


REPO = "piyush-awslab/bottlerocket-sdk"
ORIGIN = f"https://github.com/{REPO}"
SOURCE = "bef6843efc9163aa88711a517877d682aa9104c0"
BASE = "qualification/go-patches-20261209-b-base"
RUNNER = "qualification/go-patches-20261209-b-runner"
HEAD = "qualification/go-patches-20261209-b-automation"
CASES = ("create", "repeat", "refresh", "obsolete", "settled")
FILES = ("Dockerfile", "hashes/go-1.26", "hashes/go-1.27")
HASHES = {
    ".github/workflows/update-go-patches.yml": "28dba1ecab347c804510b81987f00eba34460f73ff2e7b0a9225602c1362330a",
    "tools/update-go-patches.py": "bacb74632c78737d6a09fd05babffbd498f21fe1615daa11c537369609388b92",
    "tools/update-go.sh": "1dabc48708a807580b9516cc717cee62fdf9fc301775f63aa6ffdac2e7ae0f73",
}
SDK = Path(os.environ.get("GITHUB_WORKSPACE", ".")) / "sdk"
EVIDENCE = Path(os.environ.get("RUNNER_TEMP", ".")) / "go-pr-qualification"


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def git(*args):
    return subprocess.check_output(["git", "-C", str(SDK), *args]).decode().strip()


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", f"repos/{REPO}/{path}"]))


def record(name, value):
    EVIDENCE.mkdir(exist_ok=True)
    (EVIDENCE / f"{name}.json").write_text(json.dumps(value, indent=2) + "\n")
    print("QUALIFICATION_EVIDENCE " + json.dumps({"name": name, "value": value}), flush=True)
    return value


def load(name):
    return json.loads((EVIDENCE / f"{name}.json").read_text())


def blob(content):
    return {
        "sha256": hashlib.sha256(content).hexdigest(),
        "base64": base64.b64encode(content).decode(),
    }


def content(value):
    decoded = base64.b64decode(value["base64"], validate=True)
    require(hashlib.sha256(decoded).hexdigest() == value["sha256"], "Evidence blob hash differs")
    return decoded


def owned():
    require(os.environ["GITHUB_REPOSITORY"] == REPO, "Unexpected workflow repository")
    require(os.environ["GITHUB_EVENT_NAME"] == "pull_request", "Unexpected workflow event")
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    pull = event["pull_request"]
    require(event["action"] in ("opened", "synchronize"), "Unexpected pull request event")
    for side, branch in (("base", BASE), ("head", RUNNER)):
        require(pull[side]["repo"]["full_name"] == REPO, f"Unexpected {side} repository")
        require(pull[side]["ref"] == branch, f"Unexpected {side} branch")
    driver = Path(__file__).resolve().parents[2]
    driver_sha = subprocess.check_output(["git", "-C", str(driver), "rev-parse", "HEAD"]).decode().strip()
    require(driver_sha == pull["head"]["sha"], "Driver differs from the event's runner commit")
    require(ref(RUNNER) == driver_sha, "Remote runner differs from the reviewed commit")
    for flags in ((), ("--push",)):
        require(git("remote", "get-url", *flags, "origin") == ORIGIN, "Unexpected SDK origin")
    for path, expected in HASHES.items():
        require(hashlib.sha256((SDK / path).read_bytes()).hexdigest() == expected, f"Changed source: {path}")


def ref(branch):
    matches = api(f"git/matching-refs/heads/{branch}")
    exact = [item["object"]["sha"] for item in matches if item["ref"] == f"refs/heads/{branch}"]
    require(len(exact) <= 1, "Duplicate branch ref")
    return exact[0] if exact else None


def protected_state():
    pulls = [api(f"pulls/{number}") for number in (2, 3)]
    require(all(p["state"] == "open" and not p["merged"] for p in pulls), "PR 2 or PR 3 changed")
    refs = {branch: ref(branch) for branch in ("develop", "chore/go-patch-updates", "ci/go-patch-updates")}
    require(all(refs.values()), "A protected production ref is missing")
    return {
        "refs": refs,
        "pulls": [{"number": p["number"], "state": p["state"], "merged": p["merged"]} for p in pulls],
    }


def remote():
    query = urlencode({"state": "all", "head": f"piyush-awslab:{HEAD}", "per_page": 100})
    pulls = api(f"pulls?{query}")
    require(len(pulls) < 100, "Unexpected number of matching pull requests")
    return {
        "base": ref(BASE),
        "head": ref(HEAD),
        "runner": ref(RUNNER),
        "pulls": [api(f"pulls/{pull['number']}") for pull in pulls],
    }


def current_base():
    require(not git("status", "--porcelain=v1", "--untracked-files=all"), "SDK checkout is dirty")
    require(git("branch", "--show-current") == BASE, "SDK checkout is not the test base")
    require(git("rev-parse", "HEAD") == ref(BASE), "SDK checkout is not the fresh test base")


def helper(case):
    owned()
    current_base()
    before = record(f"{case}-before", remote())
    if case in ("negative", "create"):
        require(before["base"] == SOURCE, "Initial test base differs from the reviewed source")
        require(before["head"] is None and not before["pulls"], "Test output already exists")
        record("protected", protected_state())
    else:
        previous = load(f"{CASES[CASES.index(case) - 1]}-verified")
        require(previous["case"] == CASES[CASES.index(case) - 1], "Missing previous lifecycle state")
        adoption = {"refresh": "1.26", "obsolete": "1.27"}.get(case)
        expected_base = load(f"adopt-{adoption}-commit")["commit"] if adoption else previous["remote"]["base"]
        require(before["base"] == expected_base, "Unexpected test-base transition")
        require(before["head"] == previous["remote"]["head"], "Unexpected generated-branch transition")
        require(protected_state() == load("protected"), "Production state changed")
    if case == "obsolete":
        require(len(before["pulls"]) == 1 and before["pulls"][0]["state"] == "open", "PR closed before reconciliation")
        require(not before["pulls"][0]["merged"], "PR merged before reconciliation")
        retained = record("obsolete-retained-output", {
            "head": before["head"],
            "commit": load("refresh-commit"),
            "files": load("refresh-files"),
        })
        require(retained["commit"]["sha"] == before["head"], "Retained commit differs from the generated head")
        require(retained["files"]["blobs"] == load("create-helper")["files"], "Retained generated files differ")
        for value in retained["files"]["blobs"].values():
            content(value)
    if case == "settled":
        require(before["head"] is None, "Settled run started with a generated branch")
        require(len(before["pulls"]) == 1 and before["pulls"][0]["state"] == "closed", "Settled run started with another PR state")
        require(not before["pulls"][0]["merged"], "PR merged before settled reconciliation")
    if case == "negative":
        with (SDK / "Dockerfile").open("ab") as stream:
            stream.write(b"\n")
    result = subprocess.run(
        ["python3", str(SDK / "tools/update-go-patches.py")],
        cwd=SDK, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    paths = git("diff", "--name-only").splitlines()
    receipt = record(f"{case}-helper", {
        "case": case,
        "exit_code": result.returncode,
        "body": result.stdout.decode(),
        "stderr": result.stderr.decode(),
        "paths": paths,
        "files": {path: blob((SDK / path).read_bytes()) for path in FILES},
        "base": git("rev-parse", "HEAD"),
    })
    (EVIDENCE / f"{case}.md").write_bytes(result.stdout)
    if result.returncode:
        return result.returncode
    expected = {
        "create": set(FILES), "repeat": set(FILES),
        "refresh": {"Dockerfile", "hashes/go-1.27"}, "obsolete": set(), "settled": set(),
    }
    require(case != "negative", "Dirty-tree helper unexpectedly succeeded")
    require(set(paths) == expected[case], "Inconclusive: release selection or changed paths differ")
    if case == "create":
        updates = re.findall(r"^- Go (\d+\.\d+\.\d+) to (\d+\.\d+\.\d+)\.$", receipt["body"], re.M)
        require([old for old, _ in updates] == ["1.26.11", "1.27.4"], "Inconclusive: expected two Go patch updates")
    else:
        initial = load("create-helper")
        require(receipt["files"] == initial["files"], "Inconclusive: Go content changed during qualification")
        expected_body = initial["body"]
        if case == "refresh":
            expected_body = re.sub(r"^- Go 1\.26\.11 to \d+\.\d+\.\d+\.\n", "", expected_body, flags=re.M)
        elif case in ("obsolete", "settled"):
            expected_body = ""
            current_base()
        require(receipt["body"] == expected_body, "Inconclusive: helper body or release feed changed")
    return 0


def verify(case):
    owned()
    execution = record(f"{case}-execution", {
        "helper_outcome": os.environ["HELPER_OUTCOME"],
        "publisher_outcome": os.environ["PUBLISHER_OUTCOME"],
        "action_outputs": json.loads(os.environ["ACTION_OUTPUTS"]),
    })
    helper_result = load(f"{case}-helper")
    outputs = execution["action_outputs"]
    expected_state = "closed" if case in ("obsolete", "settled") else "open"
    snapshot = None
    for attempt in range(12):
        snapshot = record(f"{case}-remote-{attempt}", remote())
        pulls = snapshot["pulls"]
        if case == "negative" or (
            len(pulls) == 1
            and pulls[0]["state"] == expected_state
            and (expected_state == "open" or snapshot["head"] is None)
            and (expected_state == "closed" or (
                pulls[0]["head"]["sha"] == snapshot["head"] == outputs.get("pull-request-head-sha")
                and (pulls[0]["body"] or "").rstrip("\n") == helper_result["body"].rstrip("\n")
            ))
        ):
            break
        time.sleep(5)
    require(protected_state() == load("protected"), "Production refs or PRs changed")
    require(snapshot["runner"] == load(f"{case}-before")["runner"], "Runner branch changed")
    if case == "negative":
        require(helper_result["exit_code"] == 1, "Unexpected helper exit code")
        require(helper_result["stderr"].strip() == "Go patch update failed: A clean working tree is required", "Wrong negative-case error")
        require(execution["helper_outcome"] == "failure", "Failed helper outcome was lost")
        require(execution["publisher_outcome"] == "skipped", "Publisher ran after helper failure")
        require(snapshot["head"] is None and not snapshot["pulls"], "Failure published a ref or PR")
    else:
        require(helper_result["exit_code"] == 0 and execution["helper_outcome"] == "success", "Helper failed")
        require(execution["publisher_outcome"] == "success", "Publisher did not succeed")
        require(snapshot["base"] == helper_result["base"], "Test base changed during publication")
        require(len(snapshot["pulls"]) == 1, "Expected exactly one generated PR")
        pull = snapshot["pulls"][0]
        require(pull["state"] == expected_state and not pull["merged"], "Unexpected real PR state")
        require(pull["user"]["login"] == "github-actions[bot]", "PR was not created by GITHUB_TOKEN")
        for side, branch in (("base", BASE), ("head", HEAD)):
            require(pull[side]["repo"]["full_name"] == REPO and pull[side]["ref"] == branch, f"Wrong PR {side}")
        if case != "create":
            initial = load("create-verified")
            require(pull["number"] == initial["remote"]["pulls"][0]["number"], "PR identity changed")
        if expected_state == "open":
            require(outputs["pull-request-number"] == str(pull["number"]), "Action returned another PR")
            require(outputs["pull-request-head-sha"] == snapshot["head"] == pull["head"]["sha"], "Head SHA differs")
            operation = {"create": "created", "repeat": "none", "refresh": "updated"}[case]
            require(outputs["pull-request-operation"] == operation, "Unexpected action operation")
            require((pull["body"] or "").rstrip("\n") == helper_result["body"].rstrip("\n"), "PR body differs from helper output")
            changed = api(f"pulls/{pull['number']}/files?per_page=100")
            require({f["filename"] for f in changed} == set(helper_result["paths"]), "PR changed paths differ")
            remote_files = {}
            for path in FILES:
                item = api(f"contents/{path}?ref={snapshot['head']}")
                remote_files[path] = blob(base64.b64decode(item["content"]))
            record(f"{case}-files", {"changes": changed, "blobs": remote_files})
            require(remote_files == helper_result["files"], "PR file content differs from verified helper output")
            commit = record(f"{case}-commit", api(f"git/commits/{snapshot['head']}"))
            require(commit["sha"] == snapshot["head"], "Retained commit differs from the generated head")
        else:
            require(snapshot["head"] is None, "Obsolete generated branch still exists")
            operation = {"obsolete": "closed", "settled": "none"}[case]
            require(outputs["pull-request-operation"] == operation, "Unexpected action operation")
            if case == "settled":
                require(load("settled-before")["head"] is None, "Settled run started with a generated branch")
        if case in ("repeat", "settled"):
            previous = load(f"{CASES[CASES.index(case) - 1]}-verified")
            require(snapshot["head"] == previous["remote"]["head"], "No-op changed the branch SHA")
        if case == "refresh":
            require(snapshot["head"] != load("repeat-verified")["remote"]["head"], "Refresh did not update the branch")
    record(f"{case}-verified", {"case": case, "remote": snapshot, "execution": execution})
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
        stream.write("verified=true\n")
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as stream:
        stream.write(f"- `{case}` verified. Evidence is in the `QUALIFICATION_EVIDENCE` log records.\n")


def adopt(line):
    owned()
    current_base()
    require(line in ("1.26", "1.27"), "Unexpected adoption line")
    prior = load(f"{'repeat' if line == '1.26' else 'refresh'}-verified")
    snapshot = record(f"adopt-{line}-before", remote())
    require(snapshot["head"] == prior["remote"]["head"], "Generated branch changed before adoption")
    require(len(snapshot["pulls"]) == 1 and snapshot["pulls"][0]["state"] == "open", "Generated PR is not open")
    require(protected_state() == load("protected"), "Production state changed")
    initial = load("create-helper")
    dockerfile = SDK / "Dockerfile"
    declaration = rb'^ENV GO' + line.replace(".", "").encode() + rb'VER="[^"]+"$'
    replacement = re.findall(declaration, content(initial["files"]["Dockerfile"]), flags=re.M)
    require(len(replacement) == 1, "Expected one verified Go declaration")
    updated, count = re.subn(declaration, lambda _: replacement[0], dockerfile.read_bytes(), flags=re.M)
    require(count == 1, "Expected one base Go declaration")
    dockerfile.write_bytes(updated)
    manifest = f"hashes/go-{line}"
    (SDK / manifest).write_bytes(content(initial["files"][manifest]))
    require(set(git("diff", "--name-only").splitlines()) == {"Dockerfile", manifest}, "Adoption changes unexpected files")
    git("diff", "--check")
    git("add", "--", "Dockerfile", manifest)
    git("-c", "user.name=github-actions[bot]", "-c",
        "user.email=41898282+github-actions[bot]@users.noreply.github.com",
        "commit", "-m", f"test(go): adopt verified Go {line} content")
    commit = git("rev-parse", "HEAD")
    require(git("rev-list", "--parents", "-n", "1", "HEAD").split() == [commit, snapshot["base"]], "Adoption is not an independent commit")
    require(commit != snapshot["head"], "Adoption used the generated head")
    owned()
    require(ref(BASE) == snapshot["base"], "Test base changed before push")
    git("push", ORIGIN, f"HEAD:refs/heads/{BASE}")
    after = record(f"adopt-{line}-after", remote())
    require(after["base"] == commit, "Adoption was not pushed to the test base")
    require(len(after["pulls"]) == 1 and after["pulls"][0]["state"] == "open" and not after["pulls"][0]["merged"], "Adoption closed or merged the PR")
    record(f"adopt-{line}-commit", {"commit": commit, "parent": snapshot["base"], "diff": git("show", "--format=fuller", "HEAD")})


def main():
    command, case = sys.argv[1:]
    require(case in ("negative", *CASES, "1.26", "1.27"), "Unknown lifecycle state")
    if command == "helper":
        return helper(case)
    if command == "verify":
        verify(case)
    elif command == "adopt":
        adopt(case)
    else:
        raise ValueError("Unknown qualification command")
    return 0


if __name__ == "__main__":
    sys.exit(main())
