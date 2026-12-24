"""Old module names must stay usable when several threads import them at once."""

import sys
import types

from tools._core_alias import alias


def test_module_picked_up_before_the_swap_still_resolves(monkeypatch):
    # A thread that arrives mid-import keeps the original module object, not the
    # one alias() puts in sys.modules. It used to be empty, so the dashboard's
    # parallel first requests could report 0 jobs.
    stale = types.ModuleType("alias_under_test")
    monkeypatch.setitem(sys.modules, "alias_under_test", stale)

    alias("alias_under_test", "remote_job_core.pipeline.deduplicator")

    target = sys.modules["remote_job_core.pipeline.deduplicator"]
    assert sys.modules["alias_under_test"] is target
    assert stale.job_fingerprint is target.job_fingerprint
