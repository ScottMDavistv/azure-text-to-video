"""R184.SETUP-120 rev 2 review, High 3: an unknown outcome must always be resolvable.
Rev 2 section 4 forbids a new verification round until an uncertain commit is "committed or definite no-write", and says a missing
receipt alone is never no-write. A request that never reached the writer leaves no receipt, ever. These tests show, on the
CURRENT ledger rules, that starting a new round is itself the proof: it moves account.challengeId under the account ETag, so
the old operation can no longer commit; reading the receipt AFTER that fence is conclusive either way. No Azure, no Fal."""
import pytest

from fal_capacity_ledger import LedgerConflict, LedgerRefused
from test_r184_protocol_v3 import V3World, _attested_activation, _record, code


def test_a_lost_request_leaves_no_receipt_and_a_new_round_makes_the_old_one_uncommittable():
    w = V3World(activate=False)
    old, old_values = _attested_activation(w)                    # the owner confirms; the request never arrives
    assert w.ledger._activation(w.acct()) is None                # no receipt and no activation, now or ever
    new, new_values = _attested_activation(w)                        # the fence: a new round supersedes the old one
    with pytest.raises(LedgerRefused) as exc:                    # the delayed original arrives late
        _record(w, old, old_values)
    assert code(exc) == "challenge_stale" and w.ledger._activation(w.acct()) is None
    _record(w, new, new_values)                                  # and the owner is not locked out
    assert w.ledger._activation(w.acct())["state"] == "active"


def test_if_the_uncertain_commit_did_land_a_new_round_is_refused_so_nothing_can_happen_twice():
    w = V3World(activate=False)
    ch, values = _attested_activation(w)
    _record(w, ch, values)                                       # it committed; only the reply was lost
    first = w.ledger._activation(w.acct())["RowKey"]
    with pytest.raises(LedgerRefused) as exc:
        _attested_activation(w)
    assert code(exc) == "activation_exists" and w.ledger._activation(w.acct())["RowKey"] == first


def test_a_commit_racing_the_new_round_loses_on_the_account_etag():
    w = V3World(activate=False)
    old, old_values = _attested_activation(w)
    done = []

    def fence(*_a, **_k):                                        # commits between the old commit's checks and its write
        if not done:
            done.append(1)
            w.table.before_batch = None
            _attested_activation(w)
    w.table.before_batch = fence
    with pytest.raises(LedgerRefused) as exc:
        _record(w, old, old_values)
    assert isinstance(exc.value, LedgerConflict) and done and w.ledger._activation(w.acct()) is None
