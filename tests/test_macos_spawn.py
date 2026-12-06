"""The production spawn path, end to end, with a real worker and no hardware.

Both library variables name files that are not loadable images, so the worker
fails while loading the first one: no libftdi/libusb function exists to call,
and no USB device can be enumerated or opened.
"""

import platform
import sys

import pytest

from juart._memory_owner import HardwareLease
from juart.backends import _macos_usbblaster as usb
from juart.backends import macos
from juart.backends.base import TransportError

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or platform.machine() not in {"arm64", "x86_64"},
    reason="the macOS worker starts only on arm64/x86_64 Darwin",
)


async def test_real_worker_reports_an_unloadable_library_and_releases_the_lease(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    libraries = []
    for variable in usb.LIBRARY_VARIABLES:
        path = tmp_path / f"{variable}.dylib"
        path.write_text("not a loadable image\n")
        monkeypatch.setenv(variable, str(path))
        libraries.append(str(path))
    assert usb.library_paths() == tuple(libraries)
    assert macos.availability()["libraries"] == libraries
    leases, workers = [], []

    class Lease(HardwareLease):
        def launch_worker(self, env, *, module):
            # No worker starts unless its environment names the stand-in files.
            assert [env.get(variable) for variable in usb.LIBRARY_VARIABLES] == libraries
            leases.append(self)
            return super().launch_worker(env, module=module)

        def spawned(self, process=None):
            workers.append(process)
            super().spawned(process)

    monkeypatch.setattr(macos, "HardwareLease", Lease)
    client = macos.MacOSTransport()
    with pytest.raises(TransportError) as error:
        await client.discover()
    assert error.value.code == "library"
    assert str(error.value).startswith(f"Cannot load {libraries[0]}: ")
    (lease,), (worker,) = leases, workers
    assert lease.path == (tmp_path / "juart" / "memory.json").resolve()
    # The worker answered, was asked to close, and was reaped before release.
    assert worker.returncode == 0
    assert client._process is None and client._lease is None
    again = HardwareLease()
    again.acquire()
    again.close()
