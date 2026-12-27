"""Regression test for the serialised developer-image mount.

A field log showed three rapid Set-Location clicks on an iPad (iOS 15.8)
printing three "Mounting..." lines in the same second, immediately followed by
BrokenPipeError and IncompleteReadError: the workers shared one persistent
event loop, so their awaits interleaved over the same device transport.
``core.ensure_developer_image`` now holds a per-loop lock.  This drives the
function with a fake mount that records how many mounts were in flight at once
-- the only thing that has to stay at 1.

A second field log showed the other failure mode: one "Mounting..." line and
then nothing for 32 minutes, because pymobiledevice3 fetches the image with a
``requests.get`` that carries no timeout and the network silently dropped it.
The black-hole test below reproduces that against a local server that accepts
connections and never answers.
"""

import asyncio
import sys
import threading

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fakegps import core

FAILED = []
RAN = 0


class MountBroke(RuntimeError):
    """Stands in for the transport error a half-finished download leaves."""


def check(name, condition, detail=""):
    global RAN
    RAN += 1
    if condition:
        print(f"ok   {name}")
    else:
        print(f"FAIL {name}{': ' + detail if detail else ''}")
        FAILED.append(name)


class FakeMounter:
    """Stands in for DeveloperDiskImageMounter; reports no image mounted."""

    def __init__(self, lockdown=None):
        pass

    async def is_image_mounted(self, image_type):
        return False


class Driver:
    def __init__(self):
        self.in_flight = 0
        self.peak = 0
        self.notes = []

    async def auto_mount(self, lockdown):
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        await asyncio.sleep(0.05)
        self.in_flight -= 1


def install_stubs(driver):
    from pymobiledevice3.services import mobile_image_mounter

    mobile_image_mounter.DeveloperDiskImageMounter = FakeMounter
    mobile_image_mounter.auto_mount = driver.auto_mount
    core.set_progress_sink(lambda message, level=None: driver.notes.append(message))


def _run_bounded(call, wait_seconds):
    """Run ``call()`` off-thread and report what it did within *wait_seconds*."""
    box = {}

    def run():
        try:
            call()
        except BaseException as exc:  # the exception is the result we want
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(wait_seconds)
    if thread.is_alive():
        return "blocked"
    return box.get("error", "returned")


def test_black_holed_github_gives_up(driver):
    """The field failure, reproduced: a server that accepts and never answers.

    pymobiledevice3 calls ``requests.get`` with no timeout, so a network that
    drops GitHub packets leaves the mount blocked forever -- the second field
    log showed one "Mounting..." line and 32 minutes of refusals after it.
    ``core._TimeoutRequests`` is the only thing between that and an error.
    """
    import socket
    import time

    import requests

    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    accepted = []

    def accept_and_say_nothing():
        while True:
            try:
                accepted.append(server.accept()[0])
            except OSError:
                return

    threading.Thread(target=accept_and_say_nothing, daemon=True).start()
    url = (f"http://127.0.0.1:{server.getsockname()[1]}"
           "/repos/doronz88/DeveloperDiskImage/git/trees/main?recursive=true")
    headers = {"Accept": "application/vnd.github+json"}

    plain = _run_bounded(lambda: requests.get(url, headers=headers), 5)
    check("unbounded, the same request hangs (this is the bug)", plain == "blocked",
          repr(plain))

    saved = (core._GITHUB_CONNECT_TIMEOUT, core._GITHUB_READ_TIMEOUT)
    core._GITHUB_CONNECT_TIMEOUT, core._GITHUB_READ_TIMEOUT = 2, 3
    driver.notes = []
    try:
        started = time.monotonic()
        wrapped = _run_bounded(
            lambda: core._TimeoutRequests(requests).get(url, headers=headers), 20)
        elapsed = time.monotonic() - started
    finally:
        core._GITHUB_CONNECT_TIMEOUT, core._GITHUB_READ_TIMEOUT = saved
        server.close()

    check("wrapped, it raises instead of hanging",
          isinstance(wrapped, requests.exceptions.RequestException), repr(wrapped))
    check("it gives up in seconds", elapsed < 10, f"{elapsed:.1f}s")
    check("the wait says which request it is in",
          any("Looking up the developer image" in n for n in driver.notes),
          str(driver.notes))

    class Spy:
        def __init__(self):
            self.kwargs = None

        def get(self, url, **kwargs):
            self.kwargs = kwargs

    spy = Spy()
    core._TimeoutRequests(spy).get("http://x", timeout=1)
    check("a caller's own timeout is left alone", spy.kwargs == {"timeout": 1},
          str(spy.kwargs))


def test_ceiling_frees_the_mount(driver):
    """A mount that never returns must not own the lock for the session.

    Both halves run on one event loop: a second loop would get a fresh lock and
    prove nothing about the first one being released.
    """
    import pymobiledevice3.services.mobile_image_mounter as m

    m.DeveloperDiskImageMounter = FakeMounter

    async def wedged(lockdown):
        await asyncio.sleep(60)

    async def good(lockdown):
        return None

    state = {"mount": wedged}

    async def dispatch(lockdown):
        await state["mount"](lockdown)

    m.auto_mount = dispatch
    import developer_disk_image.repo as ddi_repo
    untouched = ddi_repo.requests
    saved_ceiling = core._MOUNT_CEILING
    core._MOUNT_CEILING = 1
    driver.notes = []

    async def wedged_then_good():
        first = None
        try:
            await core.ensure_developer_image(object())
        except Exception as exc:
            first = exc
        state["mount"] = good
        await asyncio.wait_for(core.ensure_developer_image(object()), timeout=10)
        return first

    loop = asyncio.get_event_loop_policy().new_event_loop()
    wedged_outcome = None
    try:
        wedged_outcome = loop.run_until_complete(
            asyncio.wait_for(wedged_then_good(), timeout=30))
        check("a wedged mount is given up on with an error",
              isinstance(wedged_outcome, ConnectionError), repr(wedged_outcome))
    except Exception as exc:
        check("a wedged mount is given up on with an error", False, repr(exc))
    finally:
        loop.close()
        core._MOUNT_CEILING = saved_ceiling
        ddi_repo.requests = untouched

    check("the give-up is narrated",
          any("given up on" in n for n in driver.notes), str(driver.notes))
    check("the mount after it completes",
          any("Developer image mounted." in n for n in driver.notes),
          str(driver.notes))
    check("requests is handed back to the library",
          ddi_repo.requests is untouched, repr(ddi_repo.requests))


def main():
    driver = Driver()
    install_stubs(driver)

    async def three_clicks():
        await asyncio.gather(*(core.ensure_developer_image(object()) for _ in range(3)))

    asyncio.get_event_loop_policy().new_event_loop().run_until_complete(three_clicks())

    check("never two mounts at once", driver.peak == 1, f"peak={driver.peak}")
    check("every caller still mounts", len(driver.notes) == 6,
          f"{len(driver.notes)} progress lines: {driver.notes}")

    # The lock must belong to the loop, not to the module: a lock left behind
    # by a closed loop would block every later mount forever.
    async def other_loop_works():
        await core.ensure_developer_image(object())

    loop2 = asyncio.get_event_loop_policy().new_event_loop()
    try:
        loop2.run_until_complete(asyncio.wait_for(other_loop_works(), timeout=5))
        check("a second event loop is not deadlocked", True)
    except Exception as exc:
        check("a second event loop is not deadlocked", False, repr(exc))
    finally:
        loop2.close()

    # A device that already has the image must not trigger a mount at all.
    class MountedMounter(FakeMounter):
        async def is_image_mounted(self, image_type):
            return True

    import pymobiledevice3.services.mobile_image_mounter as m
    m.DeveloperDiskImageMounter = MountedMounter
    before = len(driver.notes)
    asyncio.get_event_loop_policy().new_event_loop().run_until_complete(
        core.ensure_developer_image(object()))
    check("already-mounted short-circuits", len(driver.notes) == before,
          f"{driver.notes[before:]}")

    # A mount that fails has to leave a line in the log naming the network,
    # because that is the only clue the field can act on.
    m.DeveloperDiskImageMounter = FakeMounter

    async def failing_mount(lockdown):
        raise MountBroke("0 bytes read on a total of 4 expected bytes")

    m.auto_mount = failing_mount
    driver.notes = []
    raised = None
    try:
        asyncio.get_event_loop_policy().new_event_loop().run_until_complete(
            core.ensure_developer_image(object()))
    except Exception as exc:
        raised = exc
    check("mount failure is re-raised", isinstance(raised, MountBroke), repr(raised))
    check("mount failure is narrated",
          any("Developer image mount failed" in n for n in driver.notes)
          and any("github.com" in n for n in driver.notes),
          str(driver.notes))

    test_black_holed_github_gives_up(driver)
    test_ceiling_frees_the_mount(driver)

    print(f"developer-image mount checks: {RAN - len(FAILED)}/{RAN} passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
