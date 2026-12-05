"""Durable Fal submission state. No provider network calls."""

from datetime import datetime, timezone
from uuid import UUID

from azure.core import MatchConditions
from azure.core.exceptions import (
    ResourceExistsError,
    ResourceNotFoundError,
    HttpResponseError,
)
from azure.data.tables import UpdateMode

PARTITION = "fal-submission-intents"


class SubmissionBlocked(RuntimeError):
    pass


def _job_id(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise SubmissionBlocked("Invalid video job ID") from exc


def create_intent(table, job_id, *, binding=None):
    """Create at most one submission intent per job."""
    job_id = _job_id(job_id)

    entity = {
        "PartitionKey": PARTITION,
        "RowKey": job_id,
        "state": "prepared",
        "providerRequestId": "",
        "createdAt": datetime.now(
            timezone.utc
        ).isoformat(),
    }

    if binding is not None:
        required = {"modelId", "projectId", "ownerId", "profile", "promptHash"}
        if type(binding) is not dict or set(binding) not in (required, required | {"durationSeconds"}):
            raise SubmissionBlocked("Invalid submission binding")
        if "durationSeconds" in binding:
            from duration_policy import STUDIO_DURATIONS
            seconds = binding["durationSeconds"]
            if type(seconds) is not int or seconds not in STUDIO_DURATIONS:
                raise SubmissionBlocked("Invalid submission duration")
        entity.update(binding)

    try:
        table.create_entity(entity)
    except ResourceExistsError as exc:
        raise SubmissionBlocked(
            "Submission intent already exists"
        ) from exc

    return job_id


def claim_intent(table, job_id):
    """Atomically transition prepared -> submitting.

    A submitting state must NEVER be automatically
    reset: a provider request may have been accepted.
    """
    job_id = _job_id(job_id)

    try:
        entity = table.get_entity(
            partition_key=PARTITION,
            row_key=job_id,
        )
    except ResourceNotFoundError as exc:
        raise SubmissionBlocked(
            "Submission intent not found"
        ) from exc

    if entity["state"] != "prepared":
        raise SubmissionBlocked(
            "Submission already claimed or unresolved"
        )

    tag = getattr(entity, "metadata", {}).get("etag")
    if not isinstance(tag, str) or not tag.strip() or tag.strip() == "*":
        raise SubmissionBlocked("Specific submission ETag required")
    updated = dict(entity)
    updated["state"] = "submitting"

    try:
        table.update_entity(
            entity=updated,
            mode=UpdateMode.REPLACE,
            etag=entity.metadata["etag"],
            match_condition=MatchConditions.IfNotModified,
        )
    except HttpResponseError as exc:
        raise SubmissionBlocked(
            "Concurrent claim or storage error; "
            "do not submit"
        ) from exc

    return {
        "job_id": job_id,
        "state": "submitting",
        "automatic_retry_allowed": False,
    }


def abandon_unsent(table, job_id):
    """submitting -> abandoned_unsent, ONLY when the caller never called the provider.

    Used when a pre-POST fence fails after the claim. A crash before this write
    leaves 'submitting', which still holds for reconciliation (fail closed).
    """
    job_id = _job_id(job_id)
    entity = table.get_entity(partition_key=PARTITION, row_key=job_id)
    if entity["state"] != "submitting" or entity.get("providerRequestId"):
        raise SubmissionBlocked("Only an unsent claim can be abandoned")
    tag = getattr(entity, "metadata", {}).get("etag")
    if not isinstance(tag, str) or not tag.strip() or tag.strip() == "*":
        raise SubmissionBlocked("Specific submission ETag required")
    updated = dict(entity)
    updated["state"] = "abandoned_unsent"
    updated["abandonedAt"] = datetime.now(timezone.utc).isoformat()
    try:
        table.update_entity(entity=updated, mode=UpdateMode.REPLACE, etag=tag,
                            match_condition=MatchConditions.IfNotModified)
    except HttpResponseError as exc:
        raise SubmissionBlocked("Abandon not recorded; claim still holds") from exc
    return {"job_id": job_id, "state": "abandoned_unsent"}


def read_intent(table, job_id):
    """Read state without changing it."""
    job_id = _job_id(job_id)

    return table.get_entity(
        partition_key=PARTITION,
        row_key=job_id,
    )


def record_provider_request_id(table, job_id, request_id, *,
                               status_url=None, response_url=None):
    """Record the Fal ID after a successful provider response.

    Must never submit a request or reset an uncertain claim.
    """
    import re

    job_id = _job_id(job_id)

    if (
        not isinstance(request_id, str)
        or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,128}", request_id
        )
    ):
        raise SubmissionBlocked("Invalid provider request ID")

    try:
        entity = read_intent(table, job_id)
    except ResourceNotFoundError as exc:
        raise SubmissionBlocked("Intent not found") from exc

    tag = getattr(entity, "metadata", {}).get("etag")
    if not isinstance(tag, str) or not tag.strip() or tag.strip() == "*":
        raise SubmissionBlocked("Specific provider persistence ETag required")

    if entity["state"] != "submitting":
        raise SubmissionBlocked(
            "Intent not awaiting provider response"
        )

    if entity.get("providerRequestId"):
        raise SubmissionBlocked(
            "Provider request ID already recorded"
        )

    if (status_url is None) != (response_url is None):
        raise SubmissionBlocked("Incomplete provider polling URLs")
    if status_url is not None:
        from fal_provider import validate_queue_url
        validate_queue_url(status_url)
        validate_queue_url(response_url)

    updated = dict(entity)
    if status_url is not None:
        updated["statusUrl"] = status_url
        updated["responseUrl"] = response_url
    updated["state"] = "submitted"
    updated["providerRequestId"] = request_id
    updated["submittedAt"] = datetime.now(
        timezone.utc
    ).isoformat()

    try:
        table.update_entity(
            entity=updated,
            mode=UpdateMode.REPLACE,
            etag=entity.metadata["etag"],
            match_condition=MatchConditions.IfNotModified,
        )
    except HttpResponseError as exc:
        raise SubmissionBlocked(
            "Provider ID persistence uncertain; "
            "manual reconciliation required"
        ) from exc

    return {
        "job_id": job_id,
        "state": "submitted",
        "provider_request_id": request_id,
        "automatic_retry_allowed": False,
    }
