#!/usr/bin/env bash
set -euo pipefail

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

cat >"${work}/main.rs" <<'EOF'
#![no_std]
#![no_main]

#[no_mangle]
pub extern "efiapi" fn efi_main(_: usize, _: usize) -> usize {
    let numerator = core::hint::black_box(u128::MAX);
    let denominator = core::hint::black_box(3_u128);
    core::hint::black_box(numerator / denominator);
    0
}

#[panic_handler]
fn panic(_: &core::panic::PanicInfo<'_>) -> ! {
    loop {
        core::hint::spin_loop();
    }
}
EOF

for arch in x86_64 aarch64; do
  rustc --edition 2021 --target "${arch}-unknown-uefi" \
    -C panic=abort -C opt-level=s \
    "${work}/main.rs" -o "${work}/${arch}.efi"
done

/usr/libexec/rust-uefi/bin/rustc --edition 2021 --target aarch64-unknown-uefi \
  -C panic=abort -C opt-level=s \
  "${work}/main.rs" -o "${work}/aarch64-dedicated.efi"

python3 - "${work}" <<'EOF'
import pathlib
import struct
import sys

for arch, machine in (("x86_64", 0x8664), ("aarch64", 0xAA64), ("aarch64-dedicated", 0xAA64)):
    image = (pathlib.Path(sys.argv[1]) / f"{arch}.efi").read_bytes()
    pe = struct.unpack_from("<I", image, 0x3C)[0]
    assert image[pe:pe + 4] == b"PE\0\0", arch
    assert struct.unpack_from("<H", image, pe + 4)[0] == machine, arch
    assert struct.unpack_from("<H", image, pe + 24)[0] == 0x20B, arch
    assert struct.unpack_from("<H", image, pe + 24 + 68)[0] == 10, arch
    print(f"{arch}: linked a PE32+ EFI application")
EOF
