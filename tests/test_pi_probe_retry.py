"""A single failed bench probe is retried once before the bench is called down."""
from unittest.mock import patch

import cloudhil.app as appmod

UP = (True, {"0483:374b"})
DOWN = (False, set())


def _reachable(results):
    with patch("cloudhil.app._pi_probe", side_effect=results) as probe:
        ok = appmod._pi_reachable()
    return ok, probe.call_count


def test_one_failed_probe_then_success_is_reachable():
    ok, calls = _reachable([DOWN, UP])
    assert ok is True
    assert calls == 2
    assert appmod._pi_snapshot()[1] == {"0483:374b"}


def test_two_failed_probes_is_unreachable():
    ok, calls = _reachable([DOWN, DOWN])
    assert ok is False
    assert calls == 2


def test_first_success_is_not_probed_twice():
    ok, calls = _reachable([UP])
    assert ok is True
    assert calls == 1
