"""YAML + one decorator: the whole instrumentation of a small agent service.

There is no telemetry code here except ``@gernas.trace``: no init, no request
context, no thread wrapping, no flush. Everything else is in ``gernas-telemetry.yaml`` next to
this file. Runs offline::

    python examples/yaml_quickstart/app.py
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import gernas


@gernas.trace
def pii_screen(text: str) -> dict:
    has_pii = "@" in text
    return {"has_pii": has_pii, "category": "pii" if has_pii else "none"}


@gernas.trace
def search_products(query: str, top_k: int = 3) -> list[dict]:
    return [{"doc_id": "card-gold", "relevance": 0.91}, {"doc_id": "card-basic", "relevance": 0.42}]


@gernas.trace
def fetch_customer(customer_id: str) -> dict:
    return {"status_code": 200, "segment": "premium"}


@gernas.trace
def call_model(prompt: str) -> dict:
    # your own model client; OpenAI / Azure OpenAI SDK calls are traced with no decorator
    return {"text": "Gold card", "usage": {"prompt_tokens": 42, "completion_tokens": 7}}


@gernas.trace
def answer_question(question: str, customer_id: str) -> dict:
    pii_screen(question)
    with ThreadPoolExecutor(max_workers=2) as pool:  # the trace follows into the threads
        products = pool.submit(search_products, question)
        customer = pool.submit(fetch_customer, customer_id)
        context = (products.result(), customer.result())
    reply = call_model(f"{question} {context}")
    return {"ok": True, "answer": reply["text"]}


@gernas.trace
def handle_request(request: dict) -> dict:
    result = answer_question(request["question"], request["customer_id"])
    return {"answered": result["ok"], "answer": result["answer"]}


if __name__ == "__main__":
    print(
        handle_request(
            {
                "id": "TXN-1001",
                "task_id": "TASK-7",
                "user_oid": "8f0c-user",
                "tenant": "retail",
                "principal_type": "human",
                "channel": "mobile",
                "type": "product_question",
                "question": "Which card suits me?",
                "customer_id": "C-42",
            }
        )
    )
