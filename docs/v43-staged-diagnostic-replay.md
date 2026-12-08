# Replaying the v4.3 staged-diagnostic checkpoint

The finish line is both exact diagnostic artifacts verified in the private
registry, the manual focused diagnostic staged with complete **zero** execution
history, and the 4.1 route unchanged. This is not the registry probe, the
36-check run, or Studio acceptance.

1. **Preflight before opening the cloud window.** Check the approved source,
   the 4.1 baseline, and fixture scopes. Verify the WSL distro, pinned Python
   imports, Docker access, OCI archive read access, and Bicep. Resolve the actual
   Azure CLI executable; don't use a shadowing shell helper. Use the plural
   `FullResourcePayloads` preview switch and explicit JSON output.
2. **Keep provenance together.** Use source revision labels, manifests, and
   smoke receipts from the same exact build. Compare registry manifest digests,
   not Docker IDs or OCI config hashes. A tiny layer returning 200 does not
   prove the larger layer's redirected data endpoint.
3. **Publish once.** Verify a release-scoped job has complete empty history
   before starting. Declare `Content-Type: application/json` and use the
   no-overrides request. Bind dispatch, execution and receipt to one job.
   Preserve the original dispatch time even if ARM rounds its start readback
   to seconds. Do not start again to recover missing evidence. Verify both
   destination digests and close the temporary writer/readers.
4. **Stage and read back.** Compare the exact identity, job definition, digest
   and complete empty execution history. `East US` means `eastus`, not
   `eastus2`. Treat absent, null and empty `ephemeralStorage` as unset;
   explicit values must still match.
5. **Close out at the checkpoint.** Recheck 4.1 and preserve the evidence.
   Report the checkpoint rather than starting the registry diagnostic.

Standard backend CI runs the packaged diagnostic cases and offline script
fixtures. Offline fixtures are not evidence of a new Azure execution.
