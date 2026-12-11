"""Kind ``retrieval`` of ``@gernas.trace`` — RAG / search / vector queries (Blueprint §2 knowledge context, §3 RAG /
Search: retrieval duration, query rewriting, Top-K, result count, empty result, ranking score).

Query text and retrieved content are recorded only with ``privacy.capture_content``
(``gernas.input`` / ``gernas.output``, PII-scrubbed).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from gernas._metrics import record
from gernas.attributes import Ctx, Metric, SpanName
from gernas.decorators._core import Call, Spec, as_list, get_field, resolve, wrap
from gernas.tracer import safe_set

F = TypeVar("F", bound=Callable[..., Any])

_SCORE = (
    "score",
    "@search.score",
    "@search.reranker_score",
    "relevance_score",
    "rerank_score",
    "similarity_score",
    "similarity",
    "relevance",
    "_score",
)
_SOURCE = ("source_id", "doc_id", "document_id", "chunk_id", "id", "key", "source")
_VERSION = ("document_version", "doc_version", "version")


def _first(item: Any, names: tuple[str, ...]) -> Any:
    value = get_field(item, *names)
    return value if value is not None else get_field(get_field(item, "metadata"), *names)


def first_score(item: Any) -> float | None:
    if (
        isinstance(item, (tuple, list))
        and len(item) >= 2
        and isinstance(item[-1], (int, float))
        and not isinstance(item[-1], bool)
    ):
        return float(item[-1])
    value = _first(item, _SCORE)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def first_source(item: Any) -> str | None:
    value = _first(item[0] if isinstance(item, (tuple, list)) and item else item, _SOURCE)
    return None if value is None else str(value)


def _client_index(call: Call) -> Any:
    """The index of a search client the decorated method belongs to (Azure ``SearchClient``)."""
    owner = call.args[0] if call.args else None
    if owner is None or isinstance(owner, (str, bytes, int, float, dict, list, tuple)):
        return None
    for name in ("_index_name", "index_name"):
        value = getattr(owner, name, None)
        if isinstance(value, str) and value:
            return value
    return None


def _azure_strategy(call: Call) -> str | None:
    """Azure AI Search: hybrid / vector / keyword from the shape of the query arguments."""
    vector = call.arg("vector_queries")
    if vector is None:
        return None
    text = call.arg("search_text")
    return "hybrid" if text not in (None, "", "*") else "vector"


class RetrievalSpec(Spec):
    op = SpanName.RETRIEVAL
    kind = "CLIENT"
    infer_failure = False  # an empty result is an answer, not an error

    def __init__(
        self,
        index_id: str | Callable[..., str] | None,
        top_k: int | None,
        strategy: str | None,
        knowledge_domain: str | None,
        query_rewritten: bool | Callable[[Any], bool] | None,
        results_from: Callable[[Any], Any] | None,
        authorization_decision: str | Callable[[Any], str] | None = None,
        failure_from: Any = None,
    ) -> None:
        self.index_id, self.top_k, self.strategy, self.knowledge_domain = index_id, top_k, strategy, knowledge_domain
        self.query_rewritten, self.results_from = query_rewritten, results_from
        self.authorization_decision = authorization_decision
        self.failure_from = failure_from

    def start(self, span: Any, call: Call) -> None:
        top_k = self.top_k
        if top_k is None:
            top_k = call.arg("top_k", default=call.arg("k", default=call.arg("top")))
        index_id = resolve(self.index_id, call) if callable(self.index_id) else self.index_id
        if not index_id:
            named = call.arg("index_id", default=call.arg("index", default=call.arg("index_name")))
            index_id = named or _client_index(call)
        call.state["index_id"] = index_id
        safe_set(span, Ctx.TOP_K, top_k if isinstance(top_k, int) else None)
        safe_set(span, Ctx.INDEX_ID, index_id)
        safe_set(span, Ctx.RETRIEVAL_STRATEGY, self.strategy or _azure_strategy(call))
        safe_set(span, Ctx.KNOWLEDGE_DOMAIN, self.knowledge_domain)
        if isinstance(self.query_rewritten, bool):
            safe_set(span, Ctx.QUERY_REWRITTEN, self.query_rewritten)

    def success(self, span: Any, call: Call, result: Any) -> None:
        raw = resolve(self.results_from, call, result) if self.results_from else result
        items = as_list(raw)
        count = len(items) if items is not None else (0 if raw is None else 1)
        call.state["count"] = count
        safe_set(span, Ctx.RESULT_COUNT, count)
        safe_set(span, Ctx.EMPTY_RESULT, count == 0)
        if items:
            safe_set(span, Ctx.RANKING_SCORE, first_score(items[0]))
            safe_set(span, Ctx.SOURCE_ID, first_source(items[0]))
            version = _first(items[0][0] if isinstance(items[0], (tuple, list)) else items[0], _VERSION)
            safe_set(span, Ctx.DOCUMENT_VERSION, None if version is None else str(version))
        from gernas import outcome

        decision = (
            resolve(self.authorization_decision, call, result)
            if callable(self.authorization_decision)
            else self.authorization_decision
        )
        safe_set(span, Ctx.AUTHORIZATION_DECISION, decision or outcome.authorization_decision(result))
        if callable(self.query_rewritten):
            flag = resolve(self.query_rewritten, call, result)
        elif self.query_rewritten is None:
            flag = outcome.query_rewritten(result)
        else:
            flag = None
        if flag is not None:
            safe_set(span, Ctx.QUERY_REWRITTEN, bool(flag))

    def finish(self, span: Any, call: Call, exc: BaseException | None) -> None:
        record(
            Metric.RETRIEVAL_CALLS,
            {
                Ctx.INDEX_ID: call.state.get("index_id"),
                Ctx.EXECUTION_STATUS: "error" if exc else call.state.get("execution_status", "ok"),
                Ctx.EMPTY_RESULT: call.state.get("count", 0) == 0 if exc is None else None,
            },
        )


def _trace_retrieval(
    *,
    index_id: str | Callable[..., str] | None = None,
    top_k: int | None = None,
    strategy: str | None = None,
    knowledge_domain: str | None = None,
    query_rewritten: bool | Callable[[Any], bool] | None = None,
    results_from: Callable[[Any], Any] | None = None,
    authorization_decision: str | Callable[[Any], str] | None = None,
    failure_from: Any = None,
) -> Callable[[F], F]:
    """Trace a retrieval / search as ``retrieval.search`` (empty results are flagged).

    Knowledge layer (Blueprint §3): ``source_id`` / ``document_version`` of the top result
    are read from common result shapes; ``authorization_decision`` records the knowledge
    access decision (``allow`` / ``deny``) when the store enforces document-level access.
    """

    def decorator(fn: F) -> F:
        return wrap(
            fn,
            RetrievalSpec(
                index_id,
                top_k,
                strategy,
                knowledge_domain,
                query_rewritten,
                results_from,
                authorization_decision,
                failure_from,
            ),
        )

    return decorator
