"""Guards shared by every test module."""

import pytest

from juart import _memory_owner


@pytest.fixture(autouse=True)
def _no_group_signals(request, monkeypatch):
    """Keep the memory owners' group kill away from the PIDs that tests invent.

    Many tests hand an owner a stand-in process with a made-up PID. A test that
    starts real helpers of its own opts in with the ``real_process_group`` marker.
    Helpers that the CLI starts in a child process are not affected.
    """
    if "real_process_group" not in request.keywords:
        monkeypatch.setattr(_memory_owner, "_end_group", lambda pid: None)
