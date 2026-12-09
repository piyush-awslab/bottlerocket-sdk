#!/usr/bin/env python3

import hashlib
import json
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Update:
    variable: str
    current: tuple[int, int, int]
    target: tuple[int, int, int]
    sha256: str


def version_text(version):
    return ".".join(map(str, version))


def git(root, *args):
    return subprocess.check_output(
        ["git", "-c", "core.filemode=true", *args], cwd=root
    )


def read_carried(root, dockerfile):
    carried = {}
    for line in dockerfile.splitlines():
        if not re.match(rb"\s*ENV\s+GO[0-9]+VER\b", line):
            continue
        match = re.fullmatch(
            rb'ENV (GO[0-9]+VER)="((?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))"',
            line,
        )
        if not match:
            raise ValueError(f"Malformed Go declaration: {line!r}")
        variable, current = (value.decode() for value in match.groups())
        version = tuple(map(int, current.split(".")))
        if variable != f"GO{version[0]}{version[1]}VER":
            raise ValueError(f"Go variable does not match its release line: {variable}")
        if variable in carried or any(
            previous[:2] == version[:2] for previous in carried.values()
        ):
            raise ValueError(f"Duplicate Go release line: {current}")
        carried[variable] = version
        manifest = root / f"hashes/go-{version_text(version[:2])}"
        expected = (
            rf"# https://go\.dev/dl/go{re.escape(current)}\.src\.tar\.gz\n"
            rf"SHA512 \(go{re.escape(current)}\.src\.tar\.gz\) = [0-9a-f]{{128}}\n"
        )
        if not re.fullmatch(expected.encode(), manifest.read_bytes()):
            raise ValueError(f"Manifest does not match the carried version: {manifest}")
    if not carried:
        raise ValueError("No carried Go release lines found")
    return carried


def select_updates(carried, payload):
    releases = json.loads(payload)
    if not isinstance(releases, list) or not releases:
        raise ValueError("Expected a nonempty Go release list")
    lines = {version[:2]: {} for version in carried.values()}
    for release in releases:
        if not isinstance(release, dict) or type(release.get("stable")) is not bool:
            raise ValueError("Invalid Go release record")
        if not release["stable"]:
            continue
        spelling = release.get("version")
        if not isinstance(spelling, str) or not re.fullmatch(
            r"go(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){0,2}", spelling
        ):
            raise ValueError(f"Invalid stable Go version: {spelling!r}")
        components = tuple(map(int, spelling[2:].split(".")))
        version = components + (0,) * (3 - len(components))
        if version[:2] not in lines:
            continue
        versions = lines[version[:2]]
        if version in versions and versions[version] != release:
            raise ValueError(f"Conflicting Go release records: {spelling}")
        versions[version] = release

    updates = []
    for variable, current in carried.items():
        versions = lines[current[:2]]
        if not versions or max(versions) < current:
            raise ValueError(f"Missing or stale releases for Go {version_text(current[:2])}")
        target = max(versions)
        release = versions[target]
        files = release.get("files")
        if not isinstance(files, list) or any(not isinstance(f, dict) for f in files):
            raise ValueError(f"Invalid source metadata for {release['version']}")
        sources = [f for f in files if f.get("kind") == "source"]
        if (
            len(sources) != 1
            or sources[0].get("filename") != f"{release['version']}.src.tar.gz"
            or not isinstance(sources[0].get("sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", sources[0]["sha256"])
        ):
            raise ValueError(f"Invalid source archive for {release['version']}")
        if target > current:
            updates.append(Update(variable, current, target, sources[0]["sha256"]))
    return tuple(updates)


def update_and_verify(root, dockerfile, updates):
    expected = {}
    for update in updates:
        before = f'ENV {update.variable}="{version_text(update.current)}"'.encode()
        after = f'ENV {update.variable}="{version_text(update.target)}"'.encode()
        dockerfile = re.sub(rb"(?m)^" + re.escape(before) + rb"$", after, dockerfile)
        expected[f"hashes/go-{version_text(update.current[:2])}"] = b""
    if updates:
        expected["Dockerfile"] = dockerfile
    modes = {name: (root / name).stat().st_mode for name in expected}

    with tempfile.TemporaryDirectory(prefix="go-patches-") as directory:
        for update in updates:
            subprocess.run(
                [str(root / "tools/update-go.sh"), version_text(update.target)],
                cwd=directory,
                stdout=sys.stderr,
                check=True,
            )
        for update in updates:
            filename = f"go{version_text(update.target)}.src.tar.gz"
            archive = (Path(directory) / filename).read_bytes()
            if hashlib.sha256(archive).hexdigest() != update.sha256:
                raise ValueError(f"Archive does not match Go release metadata: {filename}")
            expected[f"hashes/go-{version_text(update.current[:2])}"] = (
                f"# https://go.dev/dl/{filename}\n"
                f"SHA512 ({filename}) = {hashlib.sha512(archive).hexdigest()}\n"
            ).encode()

        for name, content in expected.items():
            path = root / name
            if path.is_symlink() or path.read_bytes() != content:
                raise ValueError(f"Unexpected updater content: {name}")
            if path.stat().st_mode != modes[name]:
                raise ValueError(f"Unexpected updater file mode: {name}")
        status = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
        if set(status.rstrip(b"\0").split(b"\0")) - {b""} != {
            f" M {name}".encode() for name in expected
        }:
            raise ValueError(f"Unexpected updater changes: {status!r}")
        subprocess.run(
            ["git", "diff", "--check"], cwd=root, stdout=sys.stderr, check=True
        )


def main():
    root = Path(__file__).resolve().parent.parent
    try:
        if git(root, "status", "--porcelain=v1", "--untracked-files=all"):
            raise ValueError("A clean working tree is required")
        dockerfile = (root / "Dockerfile").read_bytes()
        carried = read_carried(root, dockerfile)
        payload = subprocess.check_output(
            [
                "curl", "--fail", "--silent", "--show-error", "--location",
                "--max-time", "120", "https://go.dev/dl/?mode=json&include=all",
            ]
        )
        updates = select_updates(carried, payload)
        update_and_verify(root, dockerfile, updates)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Go patch update failed: {error}", file=sys.stderr)
        return 1

    if updates:
        changes = "\n".join(
            f"- Go {version_text(u.current)} to {version_text(u.target)}."
            for u in updates
        )
        print(
            "## Why\n\n"
            "Keep the SDK's carried Go release lines on their latest stable patches.\n\n"
            f"{changes}\n\n"
            "## Testing\n\n"
            "Ran `tools/update-go.sh` for each updated line. Its published checksum "
            "check passed. Downloaded archives also match the official release JSON "
            "SHA-256 values. Verified the exact Dockerfile and SHA-512 manifest "
            "contents, changed paths, and file modes. `git diff --check` passed.\n\n"
            "SDK builds, consumer builds, and runtime tests have not run in this workflow.\n\n"
            "## Terms of contribution\n\n"
            "By submitting this pull request, I agree that this contribution is "
            "dual-licensed under the terms of both the Apache License, version 2.0, "
            "and the MIT license."
        )
    else:
        print("All carried Go patches are current.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
