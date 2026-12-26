from fault_injector.recording.host import HostMonitor


def test_samples_while_waiting_and_forgets_on_start() -> None:
    waits: list[float] = []
    readings = iter([99.0, 99.0, 0.0, 10.0, 20.0, 60.0])
    monitor = HostMonitor(wait=waits.append, cpu_percent=lambda: next(readings))
    monitor.sleep(20)
    monitor.start()
    monitor.sleep(25)
    assert waits == [10, 10, 10, 10, 5]
    load = monitor.load(baseline_p95_ms=71.23)
    assert (load.cpu_mean_percent, load.cpu_max_percent, load.baseline_p95_ms) == (30, 60, 71.2)
