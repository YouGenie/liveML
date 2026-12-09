import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError


class Category(StrEnum):
    ACCOUNT_ACCESS = "account_access"
    WIFI = "wifi"
    LEARNING_PORTAL = "learning_portal"
    MANUAL_REVIEW = "manual_review"


class ModelAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Category


@dataclass(frozen=True)
class Prediction:
    category: Category
    input_tokens: int | None = None
    output_tokens: int | None = None


class ClassificationError(Exception):
    def __init__(self, status_code: int, code: str):
        super().__init__(code)
        self.status_code = status_code
        self.code = code


class Classifier(Protocol):
    def classify(self, text: str) -> Prediction: ...


class LMStudioClassifier:
    def __init__(
        self, client: httpx.Client, model_id: str, prompt: str, generation: dict
    ):
        self.client = client
        self.model_id = model_id
        self.system_prompt, separator, user_prompt = prompt.partition("\n---USER---\n")
        self.user_prompt = user_prompt.strip() if separator else None
        self.generation = generation

    def classify(self, text: str) -> Prediction:
        user_text = text
        if self.user_prompt is not None:
            ticket_data = json.dumps({"ticket": text}, ensure_ascii=False)
            user_text = self.user_prompt.replace("{ticket_json}", ticket_data)
        try:
            response = self.client.post(
                "chat/completions",
                json={
                    "model": self.model_id,
                    "messages": [
                        {"role": "system", "content": self.system_prompt},
                        {"role": "user", "content": user_text},
                    ],
                    "stream": False,
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {
                            "name": "ticket_category",
                            "strict": True,
                            "schema": ModelAnswer.model_json_schema(),
                        },
                    },
                    **self.generation,
                },
            )
        except httpx.TimeoutException as error:
            raise ClassificationError(504, "model_timeout") from error
        except httpx.RequestError as error:
            raise ClassificationError(503, "model_unavailable") from error

        if response.status_code in {404, 429, 503}:
            raise ClassificationError(503, "model_unavailable")
        if response.status_code == 504:
            raise ClassificationError(504, "model_timeout")
        if not response.is_success:
            raise ClassificationError(502, "model_request_failed")

        try:
            payload = response.json()
            choice = payload["choices"][0]
            if choice.get("finish_reason") != "stop":
                raise ValueError("Completion did not finish")
            raw = choice["message"]["content"]
            answer = ModelAnswer.model_validate_json(raw)
            usage = payload.get("usage") or {}
            return Prediction(
                answer.category,
                token_count(usage.get("prompt_tokens")),
                token_count(usage.get("completion_tokens")),
            )
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, ValidationError) as error:
            raise ClassificationError(502, "invalid_model_output") from error


def token_count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None
