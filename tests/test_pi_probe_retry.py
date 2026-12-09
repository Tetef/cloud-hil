"""A single failed bench probe is retried once before the bench is called down."""
import threading
from unittest.mock import patch

import cloudhil.app as appmod

UP = (True, {"0483:374b"})
DOWN = (False, set())


def _quiet_start():
    """Let the refreshes started by earlier app start-ups finish, and lift a flash marker left set
    by another test (it would skip the probe altogether). Returns whether the marker was set."""
    for thread in threading.enumerate():
        if thread.name == "cloudhil-pi-probe":
            thread.join(timeout=20)
    was_on = appmod._marker_on.is_set()
    appmod._marker_on.clear()
    return was_on


def _reachable(results):
    """The scripted answers go to this test's own probe, and to nobody else.

    Every app started by an earlier test file leaves a poller behind, and sometimes a refresh
    still in flight. They call the same `_pi_probe` from their own threads: with a plain mock
    they ate one of the answers now and then, and the count or the result was off. Here another
    thread waits until the test has read its result, then is handed the record as it stands, so
    what it writes back changes nothing.
    """
    marker_was_on = _quiet_start()
    me = threading.get_ident()
    script = list(results)
    calls: list[int] = []
    done = threading.Event()

    def probe():
        if threading.get_ident() != me:
            done.wait(timeout=10)
            with appmod._pi_lock:
                return bool(appmod._pi_cache["pi"]), set(appmod._pi_cache["usb"])
        calls.append(1)
        return script.pop(0)

    try:
        with patch("cloudhil.app._pi_probe", side_effect=probe), patch("cloudhil.app._drop_ssh_mux"):
            ok = appmod._pi_reachable()
            usb = appmod._pi_snapshot()[1]
    finally:
        done.set()
        if marker_was_on:
            appmod._marker_on.set()
    return ok, len(calls), usb


def test_one_failed_probe_then_success_is_reachable():
    ok, calls, usb = _reachable([DOWN, UP])
    assert ok is True
    assert calls == 2
    assert usb == {"0483:374b"}


def test_two_failed_probes_is_unreachable():
    ok, calls, _ = _reachable([DOWN, DOWN])
    assert ok is False
    assert calls == 2


def test_first_success_is_not_probed_twice():
    ok, calls, _ = _reachable([UP])
    assert ok is True
    assert calls == 1


def test_an_older_probe_that_answers_late_does_not_overwrite_a_newer_one():
    """The poller and a flash may probe at the same moment: the record keeps the probe that started last."""
    older_may_answer = threading.Event()
    older_started = threading.Event()
    me = threading.get_ident()
    older_id: list[int] = []

    def probe():
        ident = threading.get_ident()
        if ident == me:
            return UP                               # the newer probe: the bench answers
        if older_id and ident == older_id[0]:
            older_started.set()
            older_may_answer.wait(timeout=10)
            return DOWN                             # the older one, lost on the way, answers after it
        older_may_answer.wait(timeout=10)           # a poller left by another test file: out of the way
        with appmod._pi_lock:
            return bool(appmod._pi_cache["pi"]), set(appmod._pi_cache["usb"])

    def run_older():
        older_id.append(threading.get_ident())
        appmod._refresh_pi_cache(blocking=True)

    marker_was_on = _quiet_start()
    try:
        with patch("cloudhil.app._pi_probe", side_effect=probe), patch("cloudhil.app._drop_ssh_mux"):
            older = threading.Thread(target=run_older, daemon=True)
            older.start()
            assert older_started.wait(timeout=10)
            assert appmod._pi_reachable() is True   # its own answer, whatever the other thread does
            older_may_answer.set()
            older.join(timeout=10)
            assert not older.is_alive()
            with appmod._pi_lock:
                assert appmod._pi_cache["pi"] is True and appmod._pi_cache["usb"] == {"0483:374b"}
    finally:
        older_may_answer.set()
        if marker_was_on:
            appmod._marker_on.set()
