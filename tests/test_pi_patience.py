"""A flash that arrives while the bench host is away waits for it, up to a limit."""

from __future__ import annotations

from unittest.mock import patch

from cloudhil import app as appmod


def test_waits_until_the_host_answers_again():
    answers = iter([False, False, True])
    naps: list[float] = []
    with patch("cloudhil.app._pi_reachable", side_effect=lambda: next(answers)):
        assert appmod._pi_reachable_within(60.0, sleep=naps.append) is True
    assert len(naps) == 2 and all(0 < n <= 5.0 for n in naps)


def test_gives_up_after_the_limit():
    clock = [1000.0]

    def nap(seconds: float) -> None:
        clock[0] += seconds

    with patch("cloudhil.app._pi_reachable", return_value=False) as probe:
        assert appmod._pi_reachable_within(12.0, sleep=nap, clock=lambda: clock[0]) is False
    assert probe.call_count == 4          # at 0, 5, 10 and 12 seconds
    assert clock[0] == 1012.0


def test_no_patience_means_one_probe():
    def no_nap(seconds: float) -> None:
        raise AssertionError("no sleep")

    with patch("cloudhil.app._pi_reachable", return_value=False) as probe:
        assert appmod._pi_reachable_within(0, sleep=no_nap) is False
    assert probe.call_count == 1


def test_the_service_default_is_a_minute_and_the_suite_does_not_wait():
    import os

    assert os.environ.get("CLOUDHIL_PI_PATIENCE") == "0" and appmod._PI_PATIENCE == 0.0
    src = open(appmod.__file__, encoding="utf-8").read()
    assert 'os.environ.get("CLOUDHIL_PI_PATIENCE", "60")' in src
    assert "_pi_reachable_within(_PI_PATIENCE)" in src
