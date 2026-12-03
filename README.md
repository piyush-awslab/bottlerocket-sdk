# Bottlerocket SDK

This is the SDK for [Bottlerocket](https://github.com/bottlerocket-os/bottlerocket).

It provides the base layer used by package and variant builds.

## Contents

The SDK includes:
* Development tools from the host Linux distribution
* C and C++ cross-compilers for the target Linux distribution
* Kernel headers
* Toolchains for Rust and Go
* Software license scanner

### Availability

The [Bottlerocket SDK](https://gallery.ecr.aws/bottlerocket/bottlerocket-sdk) is available through Amazon ECR Public.

### Development

The SDK can be built on either an **x86_64** or an **aarch64** host.
```shell
make
```

The Rust toolchain includes `x86_64-unknown-uefi` and `aarch64-unknown-uefi`.
These targets use Rust compiler builtins so their libraries contain COFF objects
without requiring a C cross-compiler. Linux targets retain their existing builtins.
Run `make test-uefi` to compile and inspect an EFI application for each target
using the locally built SDK image.

The SDK also installs a pinned upstream compiler at `/usr/libexec/rust-uefi`
for ARM UEFI packages. The installation contains the complete official compiler,
Cargo, native host libraries, and `aarch64-unknown-uefi` libraries. Its compiler
libraries and linker remain private. The default Rust compiler and Linux targets
retain their existing selection.

ARM firmware packages select `/usr/libexec/rust-uefi/bin/cargo`, `rustc`, and
`rustdoc` through the existing `__cargo`, `__rustc`, and `__rustdoc` RPM macros.
The package target controls this choice on both native SDK hosts. The installer
rejects a configured host architecture that differs from the native container.

`hashes/rust-uefi` pins the upstream manifest and component archives independently
of the default Rust release. To refresh it, run `tools/update-rust-uefi.sh VERSION
EMPTY_DIRECTORY`. The updater verifies the release signatures with the checked-in
Rust release key and records their results under `configs/rust-uefi`. Review the
[signing identity](configs/rust-uefi/README.md) with the new pins.

`make test-uefi` checks both default UEFI targets and the dedicated ARM target.
It also verifies the private compiler's complete installed components, notices,
native host execution, and actual shared-library resolution. These are compiler
and link checks. Before release, build the real ARM and x86 loader packages and
an OS Rust package on both native SDK hosts. Qualify boot, Secure Boot, settings,
and updates against the resulting firmware artifacts.

See the [BUILDING](https://github.com/bottlerocket-os/bottlerocket-sdk/blob/develop/BUILDING.md) guide for more details.
