# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import json
from unittest.mock import MagicMock, patch

import pytest

from factory.chat import Message
from factory.evaluation import Earlier, EvaluationError, Evaluator, model_call

MESSAGES = [
    Message(9001, "111", "Login is broken", 1.0, "u1"),
    Message(9002, "222", "Same here, johnny", 2.0, "u2", attachments=2),
    Message(9003, "111", "Error 500", 3.0, "u3"),
]
ISSUES = [{"number": 7, "title": "Login fails", "html_url": "i7"}]
OWN = [{"id": "abc", "title": "Dark mode"}]


def found(**fields):
    return {"kind": "bug", "title": "Login fails", "problem": "Error 500", "messages": [1, 3], **fields}


def answer(*requests):
    return json.dumps({"requests": list(requests)})


class Model:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, instructions, content):
        self.calls.append((instructions, content))
        reply = self.answers.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def evaluate(*answers, **options):
    model = Model(*answers)
    return Evaluator(model).evaluate(MESSAGES, ISSUES, OWN, **options), model


def test_no_request():
    assert evaluate(answer())[0] == []


def test_two_requests():
    findings, _ = evaluate(answer(found(), found(kind="feature", title="Reset link", messages=[2])))
    assert [(finding.kind, finding.title) for finding in findings] == [("bug", "Login fails"), ("feature", "Reset link")]
    assert [message.id for message in findings[0].messages] == [9001, 9003]


def test_at_most_three_requests_are_taken():
    findings, _ = evaluate(answer(*(found(title=str(number)) for number in range(5))))
    assert [finding.title for finding in findings] == ["0", "1", "2"]


def test_the_model_sees_numbers_and_neutral_names():
    _, model = evaluate(answer())
    content = json.loads(model.calls[0][1])
    assert content["messages"] == [
        {"number": 1, "from": "Person 1", "text": "Login is broken"},
        {"number": 2, "from": "Person 2", "text": "Same here, johnny", "attachments_not_shown": 2},
        {"number": 3, "from": "Person 1", "text": "Error 500"},
    ]
    assert content["open_issues"] == [{"number": 7, "title": "Login fails"}]
    assert content["earlier_requests"] == [{"name": "R1", "title": "Dark mode"}]
    assert "9001" not in model.calls[0][1] and "111" not in model.calls[0][1]


def test_duplicates_are_resolved():
    findings, _ = evaluate(answer(found(same_issue=7), found(same_request="R1")))
    assert findings[0].issue == ISSUES[0] and findings[1].request == OWN[0]


@pytest.mark.parametrize(
    "bad",
    [
        "no json",
        "{",
        "[]",
        "{}",
        answer(found(kind="idea")),
        answer(found(title="")),
        answer(found(messages=[])),
        answer(found(messages=[4])),
        answer(found(messages=[0])),
        answer(found(messages=[9001])),
        answer(found(same_issue=8)),
        answer(found(same_request="R2")),
    ],
)
def test_an_invalid_answer_is_retried_once_and_then_an_error(bad):
    findings, model = evaluate(bad, answer(found()))
    assert len(findings) == 1 and len(model.calls) == 2
    model = Model(bad, bad, answer(found()))
    with pytest.raises(EvaluationError, match="not usable"):
        Evaluator(model).evaluate(MESSAGES, ISSUES, OWN)
    assert len(model.calls) == 2


def test_an_unreachable_model_is_an_error_without_its_details():
    failure = RuntimeError("prompt was: Login is broken")
    with pytest.raises(EvaluationError) as error:
        evaluate(failure, failure)
    assert "RuntimeError" in str(error.value) and "Login" not in str(error.value)


def test_surrounding_text_and_missing_details_are_tolerated():
    findings, _ = evaluate("Here it is:\n```json\n" + answer(found(expected=None, steps=None, question=" ")) + "\n```")
    assert (findings[0].expected, findings[0].steps, findings[0].question) == ("", [], None)


def test_a_follow_up_includes_the_earlier_request():
    _, model = evaluate(answer(found()), earlier=Earlier("Login fails\n\nIt fails", "Where?"))
    content = json.loads(model.calls[0][1])
    assert content["earlier_request"] == "Login fails\n\nIt fails" and content["question"] == "Where?"
    assert "follow-up" in model.calls[0][0]


def test_mock_ai_uses_a_fixed_rule(monkeypatch):
    monkeypatch.setenv("MOCK_AI", "true")
    with patch("factory.evaluation.llmCompletion") as completion:
        messages = [Message(1, "1", "Bug: it crashes", 1.0, "u"), Message(2, "1", "lunch?", 1.0, "u")]
        [finding] = Evaluator(model_call(None)).evaluate(messages)
    completion.assert_not_called()
    assert (finding.kind, finding.title) == ("bug", "it crashes")


def test_the_configured_model_is_called_without_tools(monkeypatch):
    monkeypatch.delenv("MOCK_AI", raising=False)
    with patch("factory.evaluation.llmCompletion") as completion:
        completion.return_value.choices = [MagicMock(message=MagicMock(content="answer"))]
        assert model_call(MagicMock(provider="gcp", lite_id="gemini/x"))("instructions", "content") == "answer"
    options = completion.call_args.kwargs
    assert options["model"] == "gemini/x" and "tools" not in options
    assert [message["content"] for message in options["messages"]] == ["instructions", "content"]
