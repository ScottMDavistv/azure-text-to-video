"""Release 5.5 (R221): at most one start of the voice job works at a time, whatever Azure does.

With a look at the queue every minute, a second start could begin while the first still works. Azure is told "at most one",
but its pages do not promise it. So each start first takes the one turn, a row in the versions table, in one conditional
write. A start that does not get it ends at once: it reads no message, claims no version and pays for nothing.

- A turn lasts longer than Azure lets a start live, so a start that was killed never shares it. The next one waits it out.
- A start that ended well gives the turn back at once. One that broke, or ended with a code other than 0, keeps it for five
  minutes: a fault that comes back every time is tried as often as with the look every five minutes, not every minute.
- If the table's answer was lost, the row is read again. Only a row with this start's own number is a turn.

The turn is no permission: every version is claimed, and its money reserved, exactly as before. It lives in a partition of
its own, so nothing that counts versions or money ever reads it.

``STUDIO_FINISHING_ONE_AT_A_TIME``: "1" is on. Missing or empty is off: nothing is read or written here, as in 5.4.4.
"""
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import film_versions as fv

SETTING = "STUDIO_FINISHING_ONE_AT_A_TIME"
PARTITION, ROW = "finishing-turn-v1", "turn"
LASTS = fv.LEASE                                 # Azure ends a start at fv.RUN_SECONDS, two minutes earlier
REST = timedelta(seconds=300)                    # after a start that broke or failed


class TurnUnknown(RuntimeError):
    """The table did not say whose turn it is. Nothing may be done."""


def on(env):
    """An odd value is refused: it must never quietly mean "off"."""
    value = env.get(SETTING) or ""
    if value not in ("", "1"):
        raise ValueError("setting not valid: " + SETTING)
    return value == "1"


class Turn:
    def __init__(self, table, *, clock=lambda: datetime.now(timezone.utc), number=None):
        self.t, self.clock, self.number = table, clock, number or str(uuid4())

    def _read(self):
        from azure.core.exceptions import AzureError, ResourceNotFoundError
        try:
            row = self.t.get_entity(partition_key=PARTITION, row_key=ROW, retry_total=0)
            doc = json.loads(row["doc"])
            return {"number": str(doc["number"]), "ends": datetime.fromisoformat(doc["ends"])}, row.metadata["etag"]
        except ResourceNotFoundError:
            return None, None
        except (AzureError, KeyError, TypeError, ValueError):
            raise TurnUnknown("turn_unknown") from None

    def _write(self, ends, etag):
        """True: written. False: someone else was first. None: no clear answer."""
        from azure.core import MatchConditions
        from azure.core.exceptions import AzureError, HttpResponseError
        row = {"PartitionKey": PARTITION, "RowKey": ROW, "doc": json.dumps({"number": self.number, "ends": ends.isoformat()})}
        try:
            self.t.submit_transaction([("create", row) if etag is None else
                                       ("update", row, {"mode": "replace", "etag": etag, "match_condition": MatchConditions.IfNotModified})], retry_total=0)
            return True
        except HttpResponseError as exc:
            return False if getattr(exc, "status_code", None) in (409, 412) else None
        except AzureError:
            return None

    def take(self):
        """True: this start may work. False: another one does, or broke a moment ago."""
        now_there, etag = self._read()
        now = self.clock()
        if now_there is not None and now < now_there["ends"]:
            return False
        done = self._write(now + LASTS, etag)
        if done is None:
            now_there, _ = self._read()
            if now_there is None or now_there["number"] != self.number:
                raise TurnUnknown("turn_unknown")         # the write may still arrive: it then only makes the next start wait
            return True
        return done

    def give_back(self, rest=timedelta(0)):
        """Only its own turn. If this fails, the turn ends by itself."""
        try:
            now_there, etag = self._read()
            if now_there is not None and now_there["number"] == self.number:
                self._write(self.clock() + rest, etag)
        except TurnUnknown:
            pass


def one_at_a_time(env, table, say, work, **kw):
    """``work()`` and its exit code, if this start has the turn; 0 if another one has it. Off: just ``work()``."""
    if not on(env):
        return work()
    turn = Turn(table, **kw)
    if not turn.take():
        say({"another_start": "works"})
        return 0
    try:
        code = work()
    except BaseException:
        turn.give_back(REST)
        raise
    turn.give_back(timedelta(0) if code == 0 else REST)
    return code
