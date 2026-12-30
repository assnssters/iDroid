<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
# Phone Share lookup compatibility

This is a narrowly scoped compatibility exception, not a claim to implement an
XNU sandbox profile. The kernel records an applied profile as one bit rather
than evaluating Apple's compiled profiles.

On the pinned iPhone14,7 firmware, Files can discover iDroid's Share extension by
UUID and list it in the sheet, yet its identifier-based activation fails. `pkd`
logs that it cannot map/unredact the LaunchServices store, asks `lsd` for a
system-appex record and gets no matching extension. Allowing only `lsd`'s profile
query for `pkd` does not fix this: `pkd` caches its own profile query too.

The no-operation `sandbox_check` compatibility path therefore covers:

- the existing `lsd` query about `/usr/libexec/locationd`;
- `lsd` querying `/usr/libexec/pkd`;
- `/usr/libexec/pkd` querying its own applied profile.

All are limited to `identity::phone()`. There is no basename match, other
callers keep the profile answer, and internal callers use the actual applied
bit. In particular, profile-vault checks do not opt into query compatibility.
Path checks, credentials, entitlements, launch jobs, containers and vouchers are
not changed. iPadOS and the other systems do not use this exception.

The no-operation query cannot distinguish a LaunchServices check from another
profile-presence check by the same daemon. Other such `pkd` self-queries therefore
observe this answer too. This compatibility guest is not a security boundary.

## Why not a broader change?

A profile's mere presence does not describe LaunchServices store access, but
the observed query has no operation argument that the kernel could evaluate
more precisely. Replacing all profile answers or all root-process answers
would change unrelated sandbox clients. Changing a daemon's UID or launch job
would instead change its identity and privileges. Firmware code and signatures
are not patched. Send/receive voucher experiments did not establish a fix for
this failure and are not part of the change. Full profile-policy emulation is
outside this compatibility fix.

## Verification before v0.14.1

These results cover the earlier pair of images. The Docker port of v0.14.1
uses a single kernel with the same lookup change for both package settings.
The UI checks below have not been repeated on that build.

Host tests exercise both query/enforcement modes, missing PIDs, exact paths,
callers, applied bits and non-phone controls. Disposable loopback-only guests
must also exercise the real UI: Files -> Share -> iDroid -> preview -> Cancel
(no queue or installed app), Share again -> preview -> Install -> final receipt
for the requested bundle -> Open and the fixture's visible screen. Directly
queuing an IPA or opening the assistant is not an activation test.

The first isolated query-only run (`52424252886`) verified activation,
cancellation and a new preview, then reached the installer's `registering`
progress state. Its test incorrectly required a final receipt immediately.
Subsequent tests waited for the exact final bundle receipt and visible Open:

| Image | Graphics | Isolated run | Result |
| --- | --- | --- | --- |
| Standard | CPU | `52426641752` | Full preview, Cancel, Install, final receipt and Open passed |
| Sileo | CPU | `52426640945` | Full preview, Cancel, Install, final receipt and Open passed |
| Standard | vGPU | `52428148781` | Full preview, Cancel, Install, final receipt and Open passed |
| Sileo | vGPU | `52432078282` | Blocked before Share; Files started but display stopped updating |

All use identical final query-only patches on their respective image bases.
The last run stayed at viewer frame 34 for a three-minute UI wait; no Share,
Install or Open success is claimed for that combination. Its cause is not
established. Prefer CPU rendering with Sileo. Tests kept tweak loading off and
used a self-written, unencrypted arm64 fixture, not an arbitrary third-party IPA.
The host suite ran 173 tests with 16 skips, exit 0. Each kernel variant passed
400 query/enforcement combinations and missing-PID controls. Full checksums,
screenshots and diagnostic commit IDs are recorded in the Actions fork's
[validation notes](https://github.com/assnssters/iDroid-On-Action/blob/main/docs/ipa-share-validation.md).
Run IDs are audit labels; owned disposable runs are cleaned only after saving
their evidence. No production guest was controlled and no tunnel was opened.
