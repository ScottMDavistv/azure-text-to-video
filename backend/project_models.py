"""Project identity, roles, and validation."""

from dataclasses import dataclass
from enum import Enum
from unicodedata import category
from uuid import UUID, uuid4

MAX_SHORT_DESCRIPTION = 240


class ProjectRole(str, Enum):
    OWNER = "owner"
    MEMBER = "member"
    ADMIN = "admin"


class ProjectStatus(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"


def validate_id(value):
    """Require a canonical UUID string."""
    if not isinstance(value, str):
        raise ValueError("ID must be a string")

    try:
        parsed = UUID(value)
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError("Invalid UUID") from exc

    if str(parsed) != value:
        raise ValueError("ID must be canonical UUID")

    return value


@dataclass(frozen=True)
class Project:
    project_id: str
    name: str
    owner_id: str
    status: ProjectStatus = ProjectStatus.ACTIVE
    short_description: str | None = None

    def __post_init__(self):
        validate_id(self.project_id)
        validate_id(self.owner_id)

        if not isinstance(self.name, str):
            raise ValueError("Invalid project name")

        if not 1 <= len(self.name.strip()) <= 120:
            raise ValueError("Project name length invalid")

        if not isinstance(self.status, ProjectStatus):
            raise ValueError("Invalid project status")


        text = self.short_description
        if text is not None and (
            type(text) is not str or not text or text != text.strip() or
            len(text.encode("utf-16-le", errors="surrogatepass")) // 2 > MAX_SHORT_DESCRIPTION or
            any(category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in text)
        ):
            raise ValueError("Invalid project short description")


def new_project(name, owner_id, *, short_description=None):
    validate_id(owner_id)

    if not isinstance(name, str):
        raise ValueError("Invalid project name")

    return Project(
        project_id=str(uuid4()),
        name=name.strip(),
        owner_id=owner_id,
        short_description=short_description,
    )
