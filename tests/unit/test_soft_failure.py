"""``failure_from=`` works on every decorator, not only on agent and tool."""

from __future__ import annotations

from opentelemetry.trace import StatusCode

import gernas


def _failed(result):
    return isinstance(result, dict) and result.get("ok") is False


def test_retrieval_reports_a_soft_failure(spans):
    @gernas.trace_retrieval(results_from=lambda r: r["items"], failure_from=gernas.failed_when("ok"))
    def search() -> dict:
        return {"ok": False, "items": []}

    search()

    (span,) = spans("retrieval.search")
    assert span.attributes["gernas.execution_status"] == "error"
    assert span.status.status_code is StatusCode.ERROR


def test_use_case_reports_a_soft_failure(spans):
    @gernas.trace_use_case("UC-SOFT", failure_from=gernas.failed_when("approved"))
    def process() -> dict:
        return {"approved": False}

    process()

    (span,) = spans("use_case.request")
    assert span.attributes["gernas.execution_status"] == "error"


def test_a_successful_result_is_unchanged(spans):
    @gernas.trace_retrieval(results_from=lambda r: r["items"], failure_from=gernas.failed_when("ok"))
    def search() -> dict:
        return {"ok": True, "items": [{"id": "a"}]}

    search()

    (span,) = spans("retrieval.search")
    assert span.attributes["gernas.execution_status"] == "ok"
    assert span.attributes["gernas.result_count"] == 1
