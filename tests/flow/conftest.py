from pathlib import Path

import pytest

from support import invariants

_HERE = Path(__file__).parent
_CHECKED = (_HERE / "agent", _HERE / "tasks", _HERE / "slow" / "test_route_lanes.py")


@pytest.fixture(autouse=True)
def _invariants(request):
    """用到 runner 的背景任務測試：掛時間線，teardown 檢查全域不變式（support/invariants.py）。
    標了 xfail 的測試不自動檢查（它自己呼叫 invariants.check 重現缺口）"""
    path = Path(str(request.node.path))
    if "runner" not in request.fixturenames or not any(path == p or p in path.parents for p in _CHECKED):
        yield None
        return
    timeline = invariants.attach(request.getfixturevalue("runner"), request.getfixturevalue("monkeypatch"))
    yield timeline
    if request.node.get_closest_marker("xfail") is None:
        invariants.check(timeline)
