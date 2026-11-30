"""A scripted stand-in for the language model, so tests run offline and repeatably.

The script is a function: given the conversation so far, return either text
or a tool call. This tests everything around the model (tools, policy,
guards, privacy, API) without testing the model itself.
"""

from __future__ import annotations

from typing import Any, Callable, List, Optional

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult


def call(name: str, **args) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call_{name}"}])


class ScriptedModel(BaseChatModel):
    script: Callable[[List[BaseMessage]], Any]
    seen: list = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages: List[BaseMessage], stop: Optional[List[str]] = None, run_manager=None, **kwargs) -> ChatResult:
        self.seen.append(messages)
        out = self.script(messages)
        if isinstance(out, str):
            out = AIMessage(content=out)
        return ChatResult(generations=[ChatGeneration(message=out)])


def last_human(messages) -> str:
    for m in reversed(messages):
        if m.type == "human":
            return m.content if isinstance(m.content, str) else str(m.content)
    return ""


def last_tool(messages):
    m = messages[-1]
    return m if m.type == "tool" else None


def echo_tools(text_script: Callable[[str], Any]):
    """Build a script: answer the human with text_script(human_text); after a
    tool runs, reply with the tool's result so tests can see it."""
    def script(messages):
        tool_msg = last_tool(messages)
        if tool_msg is not None:
            return f"Here you go: {tool_msg.content}"
        return text_script(last_human(messages))
    return script
