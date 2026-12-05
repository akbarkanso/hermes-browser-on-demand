import logging
import sys

import pytest

from browser_on_demand import logfilter
from browser_on_demand.logfilter import ROUTE_LOCAL_MARKER, TARGET_LOGGERS, RouteLocal, RouteLocalFilter


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


@pytest.fixture
def capture():
    flt = logfilter.install()
    handlers = []
    for name in TARGET_LOGGERS:
        h = Capture()
        lg = logging.getLogger(name)
        lg.addHandler(h)
        lg.setLevel(logging.DEBUG)
        handlers.append((lg, h))
    yield {name: h for (lg, h), name in zip(handlers, TARGET_LOGGERS)}
    for lg, h in handlers:
        lg.removeHandler(h)
    logfilter.uninstall(flt)


def test_drops_the_exact_hermes_warnings(capture):
    # Mirrors tools/browser_session.py _create_cloud_session_or_fallback (args + exc_info) ...
    err = RouteLocal("task-1")
    try:
        raise err
    except RouteLocal:
        logging.getLogger("tools.browser_session").warning(
            "Cloud provider %s failed (%s); falling back to local Chromium for %s",
            "BrowserOnDemandProvider", err, "task-1", exc_info=True)
    # ... and tools/browser_use_cli.py (fallback_reason is str(e)).
    logging.getLogger("tools.browser_use_cli").warning(
        "browser_exec: %s failed (%s); using local Chromium for this session", "BrowserOnDemandProvider", str(err))
    assert capture["tools.browser_session"].records == []
    assert capture["tools.browser_use_cli"].records == []


def test_drops_the_warning_from_current_hermes_browser_session_logger(capture):
    # Current Hermes main logs the fallback from browser/session.py (logger "browser.session").
    assert "browser.session" in TARGET_LOGGERS
    assert "tools.browser_session" in TARGET_LOGGERS  # older Hermes still covered
    flt_names = [type(f).__name__ for f in logging.getLogger("browser.session").filters]
    assert "RouteLocalFilter" in flt_names
    err = RouteLocal("task-2")
    try:
        raise err
    except RouteLocal:
        logging.getLogger("browser.session").warning(
            "Cloud provider %s failed (%s); falling back to local Chromium for %s",
            "BrowserOnDemandProvider", err, "task-2", exc_info=True)
    logging.getLogger("browser.session").warning("Cloud provider %s failed (%s)", "X", "HTTP 402")
    assert [r.getMessage() for r in capture["browser.session"].records] == ["Cloud provider X failed (HTTP 402)"]


def test_keeps_real_failures_and_other_records(capture):
    logging.getLogger("tools.browser_session").warning(
        "Cloud provider %s failed (%s); falling back to local Chromium for %s",
        "BrowserOnDemandProvider", RuntimeError("browser-on-demand: Browser Use create failed: HTTP 402"), "k")
    logging.getLogger("tools.browser_use_cli").info("unrelated")
    assert len(capture["tools.browser_session"].records) == 1
    assert len(capture["tools.browser_use_cli"].records) == 1


def test_filter_can_be_disabled():
    flt = RouteLocalFilter(lambda: False)
    rec = logging.LogRecord("tools.browser_session", logging.WARNING, __file__, 1, ROUTE_LOCAL_MARKER, None, None)
    assert flt.filter(rec) is True


def test_filter_matches_exc_info_only():
    flt = RouteLocalFilter()
    try:
        raise RouteLocal("k")
    except RouteLocal:
        rec = logging.LogRecord("x", logging.WARNING, __file__, 1, "no marker here", None, sys.exc_info())
    assert flt.filter(rec) is False


def test_filter_never_raises():
    flt = RouteLocalFilter(lambda: 1 / 0)
    rec = logging.LogRecord("x", logging.WARNING, __file__, 1, ROUTE_LOCAL_MARKER, None, None)
    assert flt.filter(rec) is True


def test_install_is_reload_safe():
    a = logfilter.install()
    b = logfilter.install()
    for name in TARGET_LOGGERS:
        filters = [f for f in logging.getLogger(name).filters if type(f).__name__ == "RouteLocalFilter"]
        assert filters == [b]
    logfilter.uninstall(a)
    logfilter.uninstall(b)
    for name in TARGET_LOGGERS:
        assert not [f for f in logging.getLogger(name).filters if type(f).__name__ == "RouteLocalFilter"]
