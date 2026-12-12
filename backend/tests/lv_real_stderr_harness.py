"""Subprocess harness: the shipped contained_run for all three roles, real stderr pipe.

Run only by test_long_video_hosted.py. Local Table/Blob stand-ins are the only
substitution; the timeline writer, the containment and the receipt path are real.
"""
from datetime import datetime, timezone
from pathlib import Path
import os
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import long_video_reservations as reservations  # noqa: E402
import long_video_worker as worker  # noqa: E402
from long_video_plan import QuoteLimits  # noqa: E402
from hosted_lv_fakes import MemContainer, MemTable  # noqa: E402
from test_long_video_hosted import (  # noqa: E402
    ACCOUNT, CONTAINER, OWNER, PROJECT, TARGET, World, plan, seeded_table,
)


def _noisy_media():
    """Inside a real step: every kind of console noise a dependency could make."""
    import logging
    import warnings
    import long_video_providers as providers
    real = providers.synthetic_media

    def noisy(*a, **k):
        print("NOISE-STDOUT print")
        sys.stderr.write("NOISE-STDERR write\n")
        logging.getLogger("azure.core").error("NOISE-LOGGING error")
        warnings.warn("NOISE-WARNING")
        os.write(1, b"NOISE-FD1\n")
        os.write(2, b"NOISE-FD2\n")
        return real(*a, **k)
    providers.synthetic_media = noisy


def main():
    _noisy_media()
    jobs, sources = seeded_table(), MemTable()
    container = MemContainer(TARGET, Path(tempfile.mkdtemp(prefix="lv-stderr-")))
    limits = QuoteLimits(60, 6, 1, 600)
    now = datetime.now(timezone.utc)
    quote = reservations.make_quote(plan(), project_id=PROJECT, owner_id=OWNER, limits=limits, now=now)
    reservations.persist_quote(jobs, quote)
    reservations.approve(jobs, project=PROJECT, owner=OWNER, quote_id=quote.quote_id,
                         quote_digest=quote.quote_digest, limits=limits, reauthorize=lambda: None)
    w = World.__new__(World)
    w.quote = {"quote_id": quote.quote_id, "quote_digest": quote.quote_digest}
    ports = {"worker": (jobs, sources, container, None), "settlement": (jobs, sources, None, None),
             "assembly": (jobs, sources, container, container.guarded)}
    for role in ("worker", "settlement", "assembly"):
        env = {**w.role_env(role), "STUDIO_JOB_TIMELINE": "stderr"}
        worker.contained_run(role, env=env, ports=ports[role], budget_s=300, poll_s=0, sleep=lambda _s: None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
