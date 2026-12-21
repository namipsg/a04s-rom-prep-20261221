# A04s ROM preparation

Task-specific, manually dispatched image preparation for an already unlocked
SM-A047F. It uses the pinned Custom-Super-Maker repacker and an Android 14
LineageOS 21 TrebleDroid GSI with Google apps and no bundled superuser.

This repository builds files only. It has no USB access and performs no phone
operations. It does not publish releases or modify bootloader, kernel, modem,
or boot-verification images. Stock vendor, product and odm image contents must
remain byte-identical in the generated super image.

The build downloads the exact matching Samsung firmware with the published
samloader release. It verifies the release and GSI download checksums, checks
the actual GSI properties and Google packages, and checks the stock/output
partition metadata against the read-only handset measurements in manifest.json.

The upstream main workflow is not used because its custom-ROM download step is
missing. The upstream repacker itself is fetched at the pinned commit, without
changing its source. Its license and instructions remain in its checkout.

Artifacts expire after three days. Large unpacked intermediates are removed
after validation, including on failure. No personal phone data or device serial
is uploaded. A successful build establishes image structure and preserved
partition contents; booting, hardware functionality, Play certification and
performance still require on-device checks.

Run the local validation tests with `python3 -m unittest -v`.
