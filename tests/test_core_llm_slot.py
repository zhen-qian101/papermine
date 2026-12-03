"""The cross-process cloud slot (ollama._CloudSlot): mutual exclusion and FIFO
fairness (a process that releases and immediately re-asks must not starve a
process that is already waiting)."""
import multiprocessing as mp
import os
import time

import pytest

from papermine.llm import ollama

pytestmark = pytest.mark.skipif(ollama.fcntl is None, reason="POSIX file locks only")


def test_acquire_release_and_ticket_cleanup():
    slot = ollama._CloudSlot(1)
    with slot:
        assert slot._fh is not None
        assert not list(slot.dir.glob("queue_*.wait")), "the holder keeps no ticket"
    assert slot._fh is None
    with ollama._CloudSlot(1):          # free again
        pass


def _hog(lock_dir, ready, rounds, hold):
    os.environ["PM_LOCK_DIR"] = lock_dir
    for k in range(rounds):
        with ollama._CloudSlot(1):
            if k == 0:
                ready.set()
            time.sleep(hold)            # release, then ask again at once


def _waiter(lock_dir, out):
    os.environ["PM_LOCK_DIR"] = lock_dir
    t0 = time.monotonic()
    with ollama._CloudSlot(1):
        out.put(time.monotonic() - t0)


def test_fifo_a_waiting_process_is_not_starved(tmp_path):
    ctx = mp.get_context("fork")
    lock_dir = str(tmp_path / "locks-fifo")
    ready, out = ctx.Event(), ctx.Queue()
    hog = ctx.Process(target=_hog, args=(lock_dir, ready, 10, 0.3))
    hog.start()
    assert ready.wait(10)
    w = ctx.Process(target=_waiter, args=(lock_dir, out))
    w.start()
    waited = out.get(timeout=30)
    w.join(10)
    hog.join(30)
    # the hog holds the slot for 0.3 s per round; FIFO gives the waiter the next turn,
    # polling would leave it waiting for all 10 rounds (~3 s)
    assert waited < 1.2, f"waiter starved for {waited:.2f}s"


def test_dead_and_stale_tickets_do_not_block(tmp_path):
    slot = ollama._CloudSlot(1)
    slot.dir.mkdir(parents=True, exist_ok=True)
    dead = slot.dir / f"queue_{slot.tag}_{1:020d}_{2**22 + 12345}_1.wait"     # no such pid
    dead.touch()
    stale = slot.dir / f"queue_{slot.tag}_{2:020d}_{os.getppid()}_1.wait"     # live pid, old mtime
    stale.touch()
    old = time.time() - 120
    os.utime(stale, (old, old))
    t0 = time.monotonic()
    with slot:
        pass
    assert time.monotonic() - t0 < 1.0
    assert not dead.exists() and not stale.exists()


def test_a_live_older_ticket_goes_first(tmp_path):
    slot = ollama._CloudSlot(1)
    slot.dir.mkdir(parents=True, exist_ok=True)
    other = slot.dir / f"queue_{slot.tag}_{3:020d}_{os.getppid()}_1.wait"      # older and alive
    other.touch()
    mine = slot._new_ticket()
    assert mine is not None and not slot._my_turn(mine)
    other.unlink()
    assert slot._my_turn(mine)
    mine.unlink()
