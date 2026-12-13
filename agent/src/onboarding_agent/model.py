"""The model behind the agents, swappable for tests.

AdkModel runs one ADK LlmAgent per job (drafter, reply, summarizer) with a fixed
output_schema on Gemini in Vertex AI, using the service's own service account
(GOOGLE_GENAI_USE_VERTEXAI=TRUE, GOOGLE_CLOUD_PROJECT, GOOGLE_CLOUD_LOCATION;
no API key). Each call is a fresh in-memory session: no history, no tools, no
transfer between agents.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any, Protocol

from pydantic import BaseModel

APP = "onboarding"


class Model(Protocol):
    async def generate(
        self, agent: str, instruction: str, prompt: str, schema: type[BaseModel]
    ) -> dict[str, Any]:
        """The model's answer as a JSON object. Raise on failure."""
        ...


class AdkModel:
    def __init__(self, model_id: str, temperature: float = 0.2) -> None:
        self.model_id = model_id
        self.temperature = temperature
        self._runners: dict[str, Any] = {}

    def _runner(self, agent: str, instruction: str, schema: type[BaseModel]):
        if agent not in self._runners:
            # Imported here so the service and its tests start without the SDK loaded.
            from google.adk.agents import LlmAgent
            from google.adk.runners import InMemoryRunner
            from google.genai import types

            llm = LlmAgent(
                name=agent,
                model=self.model_id,
                instruction=instruction,
                output_schema=schema,
                include_contents="none",
                disallow_transfer_to_parent=True,
                disallow_transfer_to_peers=True,
                generate_content_config=types.GenerateContentConfig(
                    temperature=self.temperature, max_output_tokens=2048
                ),
            )
            self._runners[agent] = InMemoryRunner(agent=llm, app_name=APP)
        return self._runners[agent]

    async def generate(
        self, agent: str, instruction: str, prompt: str, schema: type[BaseModel]
    ) -> dict[str, Any]:
        from google.genai import types

        runner = self._runner(agent, instruction, schema)
        user = "orchestrator"
        session = await runner.session_service.create_session(
            app_name=APP, user_id=user, session_id=uuid.uuid4().hex
        )
        text = ""
        async for event in runner.run_async(
            user_id=user,
            session_id=session.id,
            new_message=types.Content(role="user", parts=[types.Part(text=prompt)]),
        ):
            if event.is_final_response() and event.content and event.content.parts:
                text = "".join(p.text or "" for p in event.content.parts)
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("the model did not return a JSON object")
        return data


class FakeModel:
    """For tests and local runs (MODEL_STUB=true): answers from a function or a list."""

    def __init__(
        self,
        answers: list[dict[str, Any] | Exception] | Callable[[str, str], dict[str, Any]],
    ) -> None:
        self.answers = answers
        self.prompts: list[tuple[str, str]] = []

    async def generate(
        self, agent: str, instruction: str, prompt: str, schema: type[BaseModel]
    ) -> dict[str, Any]:
        self.prompts.append((agent, prompt))
        if callable(self.answers):
            return self.answers(agent, prompt)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def echo(agent: str, prompt: str) -> dict[str, Any]:
    """MODEL_STUB answers: give the input back unchanged (the orchestrator's fixed text)."""
    data = json.loads(prompt.split("\n", 1)[1])
    if agent == "drafter":
        return {"scope": "IN_SCOPE", "subject": data["subject"], "body": data["body"]}
    if agent == "summarizer":
        return {"scope": "IN_SCOPE", "headline": data["subject"], "body": ""}
    return {"scope": "OUT_OF_SCOPE", "intent": "", "reply": ""}
