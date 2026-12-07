"""Owner binding, read from the deployment environment.

The binding is the only deployment-supplied authorization input:

* STUDIO_OWNER_ENTRA_OBJECT_ID: the owner's Entra object ID (the token's
  ``oid``) in the pinned tenant. It must be read back from Entra for the
  signed-in owner at deployment; it is not the legacy 4.1 application user ID.
* STUDIO_OWNER_PROJECT_ID: the one existing project this entry may read. The
  private API still checks the app-user mapping and project membership.

If either value is absent or malformed, every protected route fails closed
(503) and only the static sign-in shell is served.
"""

from dataclasses import dataclass
from uuid import UUID

OBJECT_ID_VAR = "STUDIO_OWNER_ENTRA_OBJECT_ID"
PROJECT_ID_VAR = "STUDIO_OWNER_PROJECT_ID"


def canonical_uuid(value):
    """Return a lowercase canonical UUID string or None."""
    if not isinstance(value, str) or len(value) != 36:
        return None
    try:
        parsed = UUID(value)
    except (ValueError, TypeError, AttributeError):
        return None
    text = str(parsed)
    return text if text == value else None


@dataclass(frozen=True)
class OwnerBinding:
    object_id: str
    project_id: str


def load_owner_binding(environ):
    """Return an OwnerBinding, or None when the binding is absent or invalid."""
    object_id = canonical_uuid((environ.get(OBJECT_ID_VAR) or "").strip())
    project_id = canonical_uuid((environ.get(PROJECT_ID_VAR) or "").strip())
    if object_id is None or project_id is None:
        return None
    # Reject the nil UUID; it can never be a real principal or project.
    if object_id == "00000000-0000-0000-0000-000000000000" or \
            project_id == "00000000-0000-0000-0000-000000000000":
        return None
    return OwnerBinding(object_id=object_id, project_id=project_id)
