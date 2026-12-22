"""Keep DeepSeek's mandatory assistant field inside the current tool conversation."""
from langchain_core.messages import AIMessage
from langchain_openai import ChatOpenAI


class DeepSeekThinking(ChatOpenAI):
    """Non-streaming Chat Completions adapter. No shared cache or persistence."""

    def _create_chat_result(self, response, generation_info=None):
        result = super()._create_chat_result(response, generation_info)
        data = response if isinstance(response, dict) else response.model_dump()
        for choice, generation in zip(data["choices"], result.generations, strict=True):
            value = choice["message"].get("reasoning_content")
            if isinstance(value, str):
                generation.message.additional_kwargs["reasoning_content"] = value
        return result

    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        messages = self._convert_input(input_).to_messages()
        payload = super()._get_request_payload(messages, stop=stop, **kwargs)
        for source, sent in zip(messages, payload["messages"], strict=True):
            if isinstance(source, AIMessage):
                value = source.additional_kwargs.get("reasoning_content")
                if isinstance(value, str):
                    sent["reasoning_content"] = value
        return payload
