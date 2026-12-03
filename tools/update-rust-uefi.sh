#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 2 || ! $1 =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "Usage: $0 <Rust release> <empty acquisition directory>" >&2
  exit 2
fi

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
version=$1
work=$(python3 - "$2" <<'PYTHON'
import pathlib, sys
path = pathlib.Path(sys.argv[1])
path.mkdir(parents=True, exist_ok=True)
if any(path.iterdir()):
    raise SystemExit(f"Acquisition directory must be empty: {path}")
print(path.resolve())
PYTHON
)
mkdir -m 0700 "$work/gnupg"
fingerprint=108F66205EAEB0AAA8DD5E1C85AB96E6FA1BE5FE
gpg --batch --homedir "$work/gnupg" --import "$root/configs/rust-uefi/release-key.asc"

fetch_verified() {
  local url=$1
  local file=${url##*/}
  curl --fail --location --proto '=https' --tlsv1.2 "$url" -o "$work/$file"
  curl --fail --location --proto '=https' --tlsv1.2 "$url.asc" -o "$work/$file.asc"
  gpg --batch --homedir "$work/gnupg" --status-fd=1 \
    --verify "$work/$file.asc" "$work/$file" > "$work/$file.signature"
  awk -v trusted="$fingerprint" \
    '$2 == "VALIDSIG" && ($3 == trusted || $12 == trusted) { found = 1 }
     END { exit !found }' "$work/$file.signature"
}

fetch_verified "https://static.rust-lang.org/dist/channel-rust-$version.toml"
date=$(python3 - "$work/channel-rust-$version.toml" "$version" <<'PY'
import sys, tomllib
with open(sys.argv[1], "rb") as source:
    manifest = tomllib.load(source)
assert manifest["pkg"]["rust"]["version"].split()[0] == sys.argv[2]
print(manifest["date"])
PY
)
fetch_verified "https://static.rust-lang.org/dist/$date/channel-rust-$version.toml"
python3 - "$work/channel-rust-$version.toml" > "$work/components.tsv" <<'PY'
import sys, tomllib
with open(sys.argv[1], "rb") as source:
    manifest = tomllib.load(source)
components = [(package, f"{arch}-unknown-linux-gnu")
              for arch in ("x86_64", "aarch64")
              for package in ("rustc", "cargo", "rust-std")]
components.append(("rust-std", "aarch64-unknown-uefi"))
for package, target in components:
    component = manifest["pkg"][package]["target"][target]
    assert component["available"], (package, target)
    assert component["xz_url"].startswith(f'https://static.rust-lang.org/dist/{manifest["date"]}/')
    print(component["xz_url"], component["xz_hash"], sep="\t")
PY
while IFS=$'\t' read -r url sha256; do
  fetch_verified "$url"
  printf '%s  %s\n' "$sha256" "$work/${url##*/}" | sha256sum --check -
done < "$work/components.tsv"

python3 - "$root" "$work" "$version" "$fingerprint" <<'PY'
import hashlib, json, pathlib, shutil, sys, tomllib
root, work = map(pathlib.Path, sys.argv[1:3])
version, fingerprint = sys.argv[3:]
name = f"channel-rust-{version}.toml"
manifest = tomllib.loads((work / name).read_text())
urls = [f'https://static.rust-lang.org/dist/{manifest["date"]}/{name}']
urls += [line.split()[0] for line in (work / "components.tsv").read_text().splitlines()]
entries = []
lines = []
assert manifest["pkg"]["rust"]["version"].split()[0] == version
signatures = root / "configs/rust-uefi/signatures"
signatures.mkdir(parents=True, exist_ok=True)
for old in signatures.glob("*.asc"):
    old.unlink()
for url in urls:
    filename = url.rsplit("/", 1)[1]
    data = (work / filename).read_bytes()
    sha512 = hashlib.sha512(data).hexdigest()
    lines.extend([f"# {url}", f"SHA512 ({filename}) = {sha512}"])
    entries.append({"url": url, "sha512": sha512,
                    "signature_status": (work / f"{filename}.signature").read_text().splitlines()})
    shutil.copyfile(work / f"{filename}.asc", root / "configs/rust-uefi/signatures" / f"{filename}.asc")
receipt = {"release": version, "date": manifest["date"],
           "rust_source": manifest["pkg"]["rustc"]["git_commit_hash"],
           "trusted_primary_fingerprint": fingerprint,
           "inputs": entries}
(root / "configs/rust-uefi/release.json").write_text(json.dumps(receipt, indent=2) + "\n")
(root / "hashes/rust-uefi").write_text("\n".join(lines) + "\n")
PY
