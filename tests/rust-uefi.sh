#!/usr/bin/env bash
set -euo pipefail

python3 - <<'PY'
import hashlib
import json
import os
import pathlib
import platform
import shutil
import subprocess
import tempfile

prefix = pathlib.Path("/usr/libexec/rust-uefi")
provenance = pathlib.Path("/usr/share/bottlerocket/rust-uefi")
licenses = pathlib.Path("/usr/share/licenses/rust-uefi")
receipt = json.loads((provenance / "installation.json").read_text())
assert receipt["host"] == f"{platform.machine()}-unknown-linux-gnu"
assert receipt["target"] == "aarch64-unknown-uefi"
assert not os.environ.get("LD_LIBRARY_PATH"), "SDK must not set a global library override"
assert str(prefix / "bin") not in os.environ["PATH"].split(":")
assert pathlib.Path(shutil.which("rustc")).resolve() == pathlib.Path("/usr/libexec/rust/bin/rustc")
assert pathlib.Path(shutil.which("cargo")).resolve() == pathlib.Path("/usr/libexec/rust/bin/cargo")
for config in pathlib.Path("/etc/ld.so.conf.d").glob("*"):
    assert str(prefix) not in config.read_text()
for link in ("/usr/lib/rustlib", "/usr/lib64/rustlib"):
    assert pathlib.Path(link).resolve() == pathlib.Path("/usr/libexec/rust/lib/rustlib")


def digest(path, algorithm="sha256"):
    with path.open("rb") as source:
        return hashlib.file_digest(source, algorithm).hexdigest()


assert digest(provenance / receipt["manifest"], "sha512") == receipt["manifest_sha512"]
expected_components = {"rustc", "cargo", f'rust-std-{receipt["host"]}', f'rust-std-{receipt["target"]}'}
assert {item["component"] for item in receipt["components"]} == expected_components
for component in receipt["components"]:
    for relative, expected in component["files"].items():
        assert digest(prefix / relative) == expected, relative
for relative, expected in receipt["notices"].items():
    assert digest(licenses / relative) == expected, relative
assert receipt["notices"], "No component notices recorded"

metadata = {}
for tool in ("rustc", "rustdoc", "cargo"):
    executable = prefix / "bin" / tool
    metadata[tool] = subprocess.check_output([executable, "--version", "--verbose"], text=True)
rustc = prefix / "bin/rustc"
assert f'commit-hash: {receipt["rust_source"]}' in metadata["rustc"]
assert f'host: {receipt["host"]}' in metadata["rustc"]
assert f'release: {receipt["rust_version"].split()[0]}' in metadata["rustc"]
assert subprocess.check_output([rustc, "--print", "sysroot"], text=True).strip() == str(prefix)
linker = prefix / "lib/rustlib" / receipt["host"] / "bin/rust-lld"
metadata["linker"] = subprocess.check_output([linker, "-flavor", "gnu", "--version"], text=True)
resolutions = {}
for executable in [prefix / "bin" / name for name in ("rustc", "rustdoc", "cargo")] + [linker]:
    resolution = subprocess.check_output(["ldd", executable], text=True)
    assert "not found" not in resolution, resolution
    for line in resolution.splitlines():
        if "=>" in line and any(name in line for name in ("librustc", "libLLVM")):
            resolved = pathlib.Path(line.split("=>", 1)[1].split()[0]).resolve()
            assert resolved.is_relative_to(prefix), line
    resolutions[str(executable)] = resolution
loaded = subprocess.run([rustc, "--version"], env=dict(os.environ, LD_DEBUG="libs"), capture_output=True, text=True, check=True)
initializers = [line.strip() for line in loaded.stderr.splitlines() if "calling init:" in line]
private = [line for line in initializers if "librustc" in line or "libLLVM" in line]
assert any("librustc" in line for line in private), initializers
assert any("libLLVM" in line for line in private), initializers
for line in private:
    assert pathlib.Path(line.split("calling init:", 1)[1].strip()).resolve().is_relative_to(prefix), line
with tempfile.TemporaryDirectory() as work:
    work = pathlib.Path(work)
    (work / "host.rs").write_text('fn main() { println!("native host libraries work"); }\n')
    subprocess.run([rustc, work / "host.rs", "-o", work / "host"], check=True)
    assert subprocess.check_output([work / "host"], text=True) == "native host libraries work\n"
print(json.dumps({"metadata": metadata, "dynamic_libraries": resolutions,
                  "loaded_private_libraries": private,
                  "component_files": sum(len(item["files"]) for item in receipt["components"]),
                  "notices": len(receipt["notices"]), "native_host_program": "passed"}, indent=2))
PY
