#!/usr/bin/env python3
import argparse
import hashlib
import json
import pathlib
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib


def digest(path, algorithm="sha256"):
    with path.open("rb") as source:
        return hashlib.file_digest(source, algorithm).hexdigest()


def install(host_arch, inputs, hashes, provenance, prefix, licenses, receipt_dir):
    if host_arch not in ("x86_64", "aarch64") or host_arch != platform.machine():
        raise ValueError(f"SDK host {host_arch!r} differs from native host {platform.machine()!r}")
    if prefix.exists() and any(prefix.iterdir()):
        raise ValueError(f"Installation prefix must be empty: {prefix}")
    pins = dict(re.findall(r"^SHA512 \(([^)]+)\) = ([0-9a-f]{128})$", hashes.read_text(), re.M))
    if len(pins) != 8:
        raise ValueError("Expected one release manifest and seven component archives")
    for filename, expected in pins.items():
        if pathlib.Path(filename).name != filename or digest(inputs / filename, "sha512") != expected:
            raise ValueError(f"Invalid pinned input: {filename}")
    manifest_name, = [name for name in pins if name.endswith(".toml")]
    manifest = tomllib.loads((inputs / manifest_name).read_text())
    acquisition = json.loads((provenance / "release.json").read_text())
    if {item["url"].rsplit("/", 1)[1]: item["sha512"] for item in acquisition["inputs"]} != pins:
        raise ValueError("Acquisition receipt does not match the pinned inputs")
    host = f"{host_arch}-unknown-linux-gnu"
    target = "aarch64-unknown-uefi"
    components = [("rustc", host), ("cargo", host), ("rust-std", host), ("rust-std", target)]
    installed = []
    notices = {}
    prefix.mkdir(parents=True, exist_ok=True)
    for package, triple in components:
        component = manifest["pkg"][package]["target"][triple]
        if not component["available"]:
            raise ValueError(f"Unavailable component: {package} for {triple}")
        url = component["xz_url"]
        filename = url.rsplit("/", 1)[1]
        if not url.startswith(f'https://static.rust-lang.org/dist/{manifest["date"]}/') or filename not in pins:
            raise ValueError(f"Component outside pinned inputs: {url}")
        archive = inputs / filename
        if digest(archive) != component["xz_hash"]:
            raise ValueError(f"Component differs from release manifest: {filename}")
        with tempfile.TemporaryDirectory() as temporary:
            unpack = pathlib.Path(temporary)
            with tarfile.open(archive) as source:
                source.extractall(unpack, filter="data")
            distribution, = unpack.iterdir()
            component_name, = (distribution / "components").read_text().splitlines()
            files = {}
            for entry in (distribution / component_name / "manifest.in").read_text().splitlines():
                kind, relative = entry.split(":", 1)
                source = distribution / component_name / relative
                if kind == "file":
                    files[relative] = digest(source)
                elif kind == "dir":
                    for child in source.rglob("*"):
                        if child.is_file():
                            files[str(child.relative_to(distribution / component_name))] = digest(child)
                else:
                    raise ValueError(f"Unknown installer manifest entry: {entry}")
            subprocess.run([str(distribution / "install.sh"), f"--prefix={prefix}", "--disable-ldconfig"], check=True)
            for relative, expected in files.items():
                if digest(prefix / relative) != expected:
                    raise ValueError(f"Installed component differs from archive: {relative}")
            for source in distribution.rglob("*"):
                relative = source.relative_to(distribution)
                is_notice = any(part.lower().startswith(("license", "copying", "copyright", "notice")) for part in relative.parts)
                if not source.is_file() or not is_notice:
                    continue
                exported = pathlib.Path(distribution.name) / relative
                destination = licenses / exported
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
                notices[str(exported)] = digest(source)
                if relative.parts[0] != component_name:
                    supplemental = prefix / "share/doc/rust-uefi" / exported
                    supplemental.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, supplemental)
            installed.append({"component": component_name, "archive": filename,
                              "sha512": pins[filename], "files": files})
    receipt_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(hashes, receipt_dir / "hashes")
    shutil.copy2(inputs / manifest_name, receipt_dir / manifest_name)
    shutil.copytree(provenance, receipt_dir / "release")
    receipt = {"host": host, "target": target,
               "rust_version": manifest["pkg"]["rustc"]["version"],
               "rust_source": manifest["pkg"]["rustc"]["git_commit_hash"],
               "manifest": manifest_name, "manifest_sha512": pins[manifest_name],
               "components": installed, "notices": notices}
    (receipt_dir / "installation.json").write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host-arch", required=True)
    for name in ("inputs", "hashes", "provenance", "prefix", "licenses", "receipt-dir"):
        parser.add_argument(f"--{name}", type=pathlib.Path, required=True)
    install(**vars(parser.parse_args()))
