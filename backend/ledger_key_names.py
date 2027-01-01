"""R205, R206: the four Fal keys by purpose, and the only four vault entries the Fal keys page may touch.

Names and text forms only, without any import of ours, so that the key service does not carry the ledger's code."""
import re

ROLE_KEYS = "Ledger.Keys"                         # the key service's own identity; nothing else has it
PURPOSES = ("render", "billing", "requests", "clip")
ENTRIES = {"render": "teams-fal-happy-render", "billing": "team-fal-billing-read",
           "requests": "team-fal-requests-read", "clip": "fal-adopter-read"}
VERSION_RE = re.compile(r"[0-9a-f]{32}")
PERMIT_RE = re.compile(r"[0-9a-f]{64}")
