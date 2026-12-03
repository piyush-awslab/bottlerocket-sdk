# Rust UEFI release inputs

The trusted Rust release-signing primary key is
`108F66205EAEB0AAA8DD5E1C85AB96E6FA1BE5FE`.
The checked-in `release-key.asc` is the Rust Language tag and release key from
[rustup commit a7f257941373365ffe2370f1f8ca6360d253714b](https://github.com/rust-lang/rustup/blob/a7f257941373365ffe2370f1f8ca6360d253714b/src/rust-key.gpg.ascii).
The primary key and signing subkey fingerprints match the key published at
[the Rust Keybase identity](https://keybase.io/rust/pgp_keys.asc).
The updater accepts signatures only from this primary identity or its certified
signing subkey. A key change requires separate review.

`release.json` records the authenticated inputs, upstream source commit, and GPG
verification results. `signatures` retains each detached upstream signature.
The build selects its release from the manifest pinned in `hashes/rust-uefi`.
The acquisition receipt must match those pins. It is provenance, not a second
release selector.

The SDK installs upstream release binaries. It does not build this compiler from
source. The installation receipt under `/usr/share/bottlerocket/rust-uefi` records
every installed component file, its hash, the host and target triples, and all
exported notices. Component installers retain their complete file sets. Archive
notices outside the component manifests are retained under the private prefix's
`share/doc/rust-uefi` directory and exported with the component notices under
`/usr/share/licenses/rust-uefi`.
