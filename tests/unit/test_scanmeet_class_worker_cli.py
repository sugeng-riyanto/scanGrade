import os
from unittest.mock import Mock

import pytest

from deploy.scanmeet_class_worker import host_lock, serve


def test_worker_reuses_one_runtime_and_backs_off_then_recovers():
    stop = Mock()
    stop.is_set.side_effect = [False, False, False, True]
    iterations = Mock(side_effect=[RuntimeError("synthetic outage"), {"seen": 1, "failed": 1},
                                  {"seen": 1, "failed": 0}])
    errors, results = Mock(), Mock()
    assert serve(iterations, 5, stop, errors, results) == 0
    assert [call.args[0] for call in stop.wait.call_args_list] == [10, 20, 5]
    errors.assert_called_once_with("RuntimeError")
    assert results.call_count == 2


def test_worker_single_pass_returns_failure_without_waiting():
    stop = Mock()
    stop.is_set.return_value = False
    assert serve(lambda: {"failed": 1}, 0, stop, Mock(), Mock()) == 1
    stop.wait.assert_not_called()


@pytest.mark.skipif(os.name != "posix", reason="Linux media worker uses flock")
def test_worker_lock_does_not_allow_two_local_reconcilers(tmp_path):
    path = tmp_path / "worker.lock"
    with host_lock(path) as first:
        assert first
        with host_lock(path) as second:
            assert not second
    with host_lock(path) as after_release:
        assert after_release
