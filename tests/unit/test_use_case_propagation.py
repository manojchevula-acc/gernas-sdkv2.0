"""A per-request use case id reaches every child span, so cost is attributed correctly."""

from __future__ import annotations

import gernas


def test_children_carry_the_per_request_use_case_id(spans):
    @gernas.trace_tool("inner_tool")
    def inner() -> int:
        return 1

    @gernas.trace_use_case("UC-PER-REQUEST")
    def request() -> int:
        return inner()

    request()

    (use_case,) = spans("use_case.request")
    (tool,) = spans("tool.call")
    assert use_case.attributes["gernas.use_case_id"] == "UC-PER-REQUEST"
    assert tool.attributes["gernas.use_case_id"] == "UC-PER-REQUEST"


def test_the_override_ends_with_the_use_case_span(spans):
    @gernas.trace_tool("inside_tool")
    def inside() -> int:
        return 1

    @gernas.trace_use_case("UC-SCOPED")
    def request() -> int:
        return inside()

    request()
    inside()

    inside_spans = spans("tool.call")
    assert inside_spans[0].attributes["gernas.use_case_id"] == "UC-SCOPED"
    assert inside_spans[1].attributes["gernas.use_case_id"] == "UC-TEST"  # back to the configured id
