# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Compare document chat answers: old pipeline (StreamingChat) vs agent (AgentChat).

Runs every question in questions.json through both implementations against the real
knowledge pack and model, then scores the in-scope answers with Ragas:
  - faithfulness: is the answer supported by the context the model was given?
  - context precision: is the context it was given relevant to the reference answer?
  - context recall: does the context cover what the reference answer needs?
  - answer relevancy: does the answer address the question?
It also records searches, tokens and time per turn, the answers to out-of-scope
questions (for reading), and whether small-talk follow-ups triggered a search.

Run inside the haiven image, from /app:
  python -m evals.document_chat.run_eval --runs 2 --out /out
"""
import argparse
import json
import os
import statistics
import time
from pathlib import Path

from langchain_litellm import ChatLiteLLM
from ragas import EvaluationDataset, RunConfig, evaluate
from ragas.dataset_schema import SingleTurnSample
from ragas.embeddings import LangchainEmbeddingsWrapper
from ragas.llms import LangchainLLMWrapper
from ragas.metrics import (
    Faithfulness,
    LLMContextPrecisionWithReference,
    LLMContextRecall,
    ResponseRelevancy,
)

import llms.agent_tools as agent_module
from config_service import ConfigService
from embeddings.client import LiteLLMEmbeddings
from knowledge_manager import KnowledgeManager
from llms.agent_chat import AgentChat
from llms.chats import StreamingChat
from llms.clients import ChatClientFactory

QUESTIONS = Path(__file__).parent / "questions.json"
METRICS = {
    "faithfulness": "faithfulness",
    "llm_context_precision_with_reference": "context_precision",
    "context_recall": "context_recall",
    "answer_relevancy": "answer_relevancy",
}


class Recorder:
    """Wraps the search functions to record what context the model was given."""

    def __init__(self, knowledge_base):
        self.contexts = []
        self.searches = 0

        pipeline_search = knowledge_base.similarity_search_on_multiple_documents
        agent_search = knowledge_base.similarity_search_on_multiple_documents_with_scores
        agent_filter = agent_module.filter_relevant

        def record_pipeline(*args, **kwargs):
            results = pipeline_search(*args, **kwargs)
            self.searches += 1
            self.contexts.extend(d.page_content for d in results)
            return results

        def record_agent_search(*args, **kwargs):
            self.searches += 1
            return agent_search(*args, **kwargs)

        def record_agent_filter(results_with_scores):
            kept = agent_filter(results_with_scores)
            self.contexts.extend(d.page_content for d in kept)
            return kept

        knowledge_base.similarity_search_on_multiple_documents = record_pipeline
        knowledge_base.similarity_search_on_multiple_documents_with_scores = (
            record_agent_search
        )
        agent_module.filter_relevant = record_agent_filter

    def reset(self):
        self.contexts = []
        self.searches = 0


def run_turn(chat, recorder, document_keys, question):
    recorder.reset()
    tokens = {"prompt": 0, "completion": 0}
    started = time.time()
    first_token_at = None
    for event, _ in chat.run_with_document(document_keys, question):
        event = str(event)
        if event.startswith("event: token_usage"):
            usage = json.loads(event.split("data:", 1)[1])
            tokens["prompt"] += usage.get("prompt_tokens", 0)
            tokens["completion"] += usage.get("completion_tokens", 0)
        elif first_token_at is None and event.strip():
            first_token_at = time.time()
    finished = time.time()
    return {
        "question": question,
        "answer": chat.memory[-1].content,
        "contexts": list(dict.fromkeys(recorder.contexts)),
        "searches": recorder.searches,
        "prompt_tokens": tokens["prompt"],
        "completion_tokens": tokens["completion"],
        "seconds_to_first_token": round((first_token_at or finished) - started, 2),
        "seconds_total": round(finished - started, 2),
    }


def collect(approach, new_chat, recorder, questions):
    keys = questions["document_keys"]
    turns = {"in_scope": [], "out_of_scope": [], "no_search_follow_ups": []}

    for item in questions["in_scope"]:
        turn = run_turn(new_chat(), recorder, keys, item["question"])
        turn.update(id=item["id"], reference=item["reference"])
        turns["in_scope"].append(turn)
        print(f"  [{approach}] {item['id']}: {turn['searches']} searches")

    for item in questions["out_of_scope"]:
        turn = run_turn(new_chat(), recorder, keys, item["question"])
        turn.update(id=item["id"], expected=item["expected"])
        turns["out_of_scope"].append(turn)

    for item in questions["no_search_follow_ups"]:
        chat = new_chat()
        run_turn(chat, recorder, keys, item["opener"])
        turn = run_turn(chat, recorder, keys, item["question"])
        turn.update(id=item["id"])
        turns["no_search_follow_ups"].append(turn)

    return turns


def score(turns, judge, embeddings):
    samples = [
        SingleTurnSample(
            user_input=t["question"],
            response=t["answer"],
            retrieved_contexts=t["contexts"] or ["(no context retrieved)"],
            reference=t["reference"],
        )
        for t in turns
    ]
    result = evaluate(
        dataset=EvaluationDataset(samples=samples),
        metrics=[
            Faithfulness(),
            LLMContextPrecisionWithReference(),
            LLMContextRecall(),
            ResponseRelevancy(strictness=1),  # Gemini rejects n>1 candidates
        ],
        llm=judge,
        embeddings=embeddings,
        run_config=RunConfig(max_workers=4, timeout=240),
        show_progress=False,
    )
    frame = result.to_pandas()
    for turn, (_, row) in zip(turns, frame.iterrows()):
        for column, name in METRICS.items():
            value = row.get(column)
            turn[name] = None if value is None or value != value else float(value)


def mean(values):
    values = [v for v in values if v is not None]
    return round(statistics.mean(values), 3) if values else None


def summarize(runs):
    lines = ["| Metric | Pipeline | Agent |", "|---|---|---|"]
    for name in [*METRICS.values(), "searches", "prompt_tokens", "completion_tokens",
                 "seconds_to_first_token", "seconds_total"]:
        row = []
        for approach in ("pipeline", "agent"):
            per_run = [mean([t[name] for t in run[approach]["in_scope"]]) for run in runs]
            spread = f" ({min(per_run)}–{max(per_run)})" if len(per_run) > 1 else ""
            row.append(f"{mean(per_run)}{spread}")
        lines.append(f"| {name} | {row[0]} | {row[1]} |")

    lines += ["", "Small-talk follow-ups (searches run):"]
    for approach in ("pipeline", "agent"):
        counts = [t["searches"] for run in runs for t in run[approach]["no_search_follow_ups"]]
        lines.append(f"- {approach}: {counts}")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--out", default="evals/document_chat/results")
    parser.add_argument("--judge", default="gemini/gemini-3.8-flash")
    parser.add_argument("--limit", type=int, help="only the first N questions of each group")
    args = parser.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    questions = json.loads(QUESTIONS.read_text())
    if args.limit:
        for group in ("in_scope", "out_of_scope", "no_search_follow_ups"):
            questions[group] = questions[group][: args.limit]

    config = ConfigService()
    knowledge_manager = KnowledgeManager(config_service=config)
    model_config = config.get_model(config.get_default_chat_model())
    client_factory = ChatClientFactory(config)
    recorder = Recorder(knowledge_manager.knowledge_base_documents)

    implementations = {
        "pipeline": lambda: StreamingChat(client_factory.new_chat_client(model_config), knowledge_manager),
        "agent": lambda: AgentChat(client_factory.new_chat_client(model_config), knowledge_manager),
    }

    judge = LangchainLLMWrapper(ChatLiteLLM(model=args.judge, temperature=0))
    embeddings = LangchainEmbeddingsWrapper(
        LiteLLMEmbeddings(model=config.load_embedding_model().config["model"])
    )

    runs = []
    for run_index in range(args.runs):
        print(f"Run {run_index + 1}/{args.runs}")
        run = {}
        for approach, new_chat in implementations.items():
            run[approach] = collect(approach, new_chat, recorder, questions)
            print(f"  scoring {approach}...")
            score(run[approach]["in_scope"], judge, embeddings)
        runs.append(run)
        (out / "results.json").write_text(json.dumps(runs, indent=2))

    summary = summarize(runs)
    meta = (
        f"Generator: {model_config.lite_id} · Judge: {args.judge} · "
        f"Runs: {args.runs} · In-scope questions: {len(questions['in_scope'])}\n\n"
    )
    (out / "summary.md").write_text(meta + summary + "\n")
    print("\n" + meta + summary)


if __name__ == "__main__":
    os.environ.setdefault("LITELLM_LOG", "ERROR")
    main()
