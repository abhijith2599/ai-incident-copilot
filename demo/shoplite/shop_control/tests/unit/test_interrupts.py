import signal
import threading

import pytest

from shop_control.interrupts import hold_interrupts


def test_ctrl_c_waits_for_the_end_of_the_outermost_block() -> None:
    steps = []
    with pytest.raises(KeyboardInterrupt), hold_interrupts():
        with hold_interrupts():
            signal.raise_signal(signal.SIGINT)
            steps.append("inner")
        steps.append("outer")
    assert steps == ["inner", "outer"]


def test_handlers_are_restored() -> None:
    before = signal.getsignal(signal.SIGINT)
    with hold_interrupts():
        pass
    assert signal.getsignal(signal.SIGINT) is before


def test_outside_the_main_thread_the_block_simply_runs() -> None:
    steps: list[str] = []

    def work() -> None:
        with hold_interrupts():
            steps.append("ran")

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    assert steps == ["ran"]
