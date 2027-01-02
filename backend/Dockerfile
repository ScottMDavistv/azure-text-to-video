# Docker Official Image, linux/amd64 manifest for the existing 3.12-slim family.
FROM python:3.12-slim@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217

WORKDIR /app

COPY requirements.txt .

# Optional local wheel archive when the builder cannot reach PyPI.
# Its SHA-256 is a build input (and cache key); archive contents are not saved in a layer.
ARG V501_WHEELHOUSE_SHA256=""
RUN --mount=type=bind,source=.,target=/mnt/v501-build \
    set -eu; \
    if [ -f /mnt/v501-build/v501_wheelhouse.tar ]; then \
        test -n "$V501_WHEELHOUSE_SHA256"; \
        printf '%s  /mnt/v501-build/v501_wheelhouse.tar\n' "$V501_WHEELHOUSE_SHA256" | sha256sum --check --strict --status; \
        mkdir -p /tmp/v501-wheels; \
        tar --no-same-owner --no-same-permissions -xf /mnt/v501-build/v501_wheelhouse.tar -C /tmp/v501-wheels; \
        export PIP_NO_INDEX=1 PIP_FIND_LINKS=/tmp/v501-wheels; \
    else \
        test -z "$V501_WHEELHOUSE_SHA256"; \
    fi; \
    pip install --no-cache-dir -r requirements.txt; \
    rm -rf /tmp/v501-wheels

COPY main.py .
COPY studio_billing_snapshot.py studio_billing_routes.py .
COPY one_clip_intake_routes.py .
COPY long_video_plan.py long_video_reservations.py long_video_routes.py long_video_storage_names.py .
# R184 v3: Studio R184 mode (ledger preview/approve/cancel). Ledger client side only; no writer, no worker.
# 5.4: reference images (Pillow decodes and re-encodes them here; the sender only reads their records).
COPY reference_images.py .
# 5.4 part 2: versions of a finished video. The finishing job itself is another image.
COPY azure_post.py content_safety.py film_logo.py film_override_routes.py film_segment_routes.py film_segments.py film_versions.py film_version_routes.py film_voice.py film_words.py .
# R208, R259: the check of ADMIN's new sign-in
COPY fresh_sign_in.py sign_in_claims.py ledger_key_names.py .
# R205: the Fal keys page
COPY fal_key_callers.py fal_key_routes.py long_video_money.py find_work.py .
COPY ledger_studio.py ledger_builds.py ledger_identity.py ledger_payload_rows.py ledger_client.py ledger_wire_schema.py ledger_inventory.py ledger_setup.py ledger_writer_protocol.json .
COPY long_video_cancel.py long_video_cancel_proof.py long_video_settlement.py long_video_billing.py long_video_attempt_proof.py .
# Release 5.0.1: owner-only private export route and its verified-receipt dependencies.
# The API image has no FFmpeg, provider adapters or worker entry point.
COPY long_video_export_routes.py long_video_delivery.py long_video_publisher.py long_video_publication_proof.py long_video_assembly.py long_video_hosted.py .
COPY long_video_dev_enrollment.py first_user_onboarding.py .
COPY fal_settlement_evidence.py fal_capture_envelope.py .
COPY video_routes.py .
COPY job_admin_auth.py .
COPY job_management.py .
COPY job_admin_routes.py .
COPY storage.py .
COPY jobs.py .
COPY worker.py synthetic_scene_plan.py .
COPY job_queue.py dispatch_recovery.py .
COPY consumer.py .
COPY queue_lease.py .
COPY stale_jobs.py .
COPY worker_service.py worker_readiness.py .
COPY worker_cli.py .
COPY provider_config.py .
COPY video_provider.py .
COPY render_request.py duration_policy.py paid_admission.py .
COPY provider_errors.py .
COPY provider_execution.py .
COPY provider_credentials.py .
COPY provider_status.py .
COPY provider_cli.py .
COPY fal_provider.py .
COPY fal_config.py .
COPY fal_polling.py .
COPY video_download.py .
COPY video_delivery.py .
COPY fal_renderer.py .
COPY render_pipeline.py .

# 5.4: the API does not run as root. It writes nothing under /app in Azure.
EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]

COPY api_access.py intake_scope.py job_timeline.py worker_status_events.py .

COPY worker_retry.py .

COPY render_budget.py .

COPY operational_events.py r184_observability.py .

COPY runtime_security.py .

COPY operations_cli.py .

# Bulk 01-03 project and budget orchestration modules.
# Project API remains disabled until ENABLE_PROJECT_ROUTES=true
# and a trusted OIDC issuer, audience, mapping table are configured.
COPY project_models.py project_access.py project_store.py project_security.py .
COPY project_oidc.py project_api_routes.py project_video_routes.py studio_one_clip.py studio_job_history.py .
COPY hosted_studio_one_clip.py studio_project_limits.py .
COPY studio_settlement_status.py studio_settlement_records.py studio_runtime_readiness.py .
COPY finance_controls.py fal_budget_guard.py .
COPY deadline_send.py .
COPY financial_outbox.py safe_reconciliation.py budget_hold_events.py .
COPY job_scheduler.py held_jobs.py held_job_dispatch.py held_job_coordinator.py .
COPY provider_submission_ledger.py fal_safe_submission.py fal_safe_recovery.py .
COPY budgeted_fal_execution.py budgeted_worker_service.py .

COPY fal_billing_reconciliation.py .

COPY reconciliation_runner.py .

COPY paid_job_finalization.py finance_recovery.py .

# Stage A non-billable recovery modules; not registered as entrypoints.
COPY distributed_fairness.py stage_a_dispatch.py stage_a_coordinator.py .
COPY stage_a_runtime.py stage_a_runtime_cli.py notification_inbox.py .
COPY paid_job_finalization.py .

COPY notification_consumer.py paid_job_recovery.py .

# Synthetic attempt finalization dependencies; no entrypoint activation.
COPY synthetic_attempts.py synthetic_artifacts.py .

COPY synthetic_worker_cli.py synthetic_job_renderer.py .
COPY project_signing_keys.py .

# Inert one-clip adapter dependencies; no entrypoint or readiness activation.
COPY fal_one_clip.py one_clip_media.py one_clip_receipts.py one_clip_events.py one_clip_diagnostics.py .

COPY v43_private_probe/ /app/v43_private_probe/

USER 10001:10001
