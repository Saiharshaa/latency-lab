import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("audit", Path(__file__).parent.parent / "audit" / "lowlat_audit.py")
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def test_parse_cpulist():
    assert audit.parse_cpulist("0-2,5,7-8") == {0, 1, 2, 5, 7, 8}
    assert audit.parse_cpulist("") == set()


def _rt(monkeypatch, runtime, period):
    vals = {"kernel.sched_rt_runtime_us": runtime, "kernel.sched_rt_period_us": period}
    monkeypatch.setattr(audit, "sysctl", lambda n: vals.get(n, "0"))
    return next(c for c in audit.checks(set()) if c.id == "rt_throttle")


def test_rt_throttling_logic(monkeypatch):
    assert _rt(monkeypatch, "950000", "1000000").status == audit.WARN  # 50 ms stall
    assert "50 ms" in _rt(monkeypatch, "950000", "1000000").found
    assert _rt(monkeypatch, "-1", "1000000").status == audit.PASS
    assert _rt(monkeypatch, "1000000", "1000000").status == audit.PASS  # runtime == period: no throttling


def test_nohz_full_null_does_not_crash(monkeypatch):
    # Stock distro kernels (before the late-2025 fix) show "(null)" in this file when nohz_full= is not set.
    real = audit.read
    monkeypatch.setattr(audit, "read", lambda path, default=None: "(null)" if path.endswith("/cpu/nohz_full")
                        else ("2-3" if path.endswith("/cpu/isolated") else real(path, default)))
    iso = next(c for c in audit.checks({2, 3}) if c.id == "isolation")
    assert iso.status == audit.PASS
    assert "nohz_full=none" in iso.found
