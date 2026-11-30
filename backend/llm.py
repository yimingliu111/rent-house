"""Small Chat Completions client. The API secret never leaves this module's request."""
import json
import os
from http.client import HTTPException
from time import monotonic
from urllib import error, request
from urllib.parse import urlparse


class ProviderError(Exception):
    """An operator-facing, redacted provider error."""


class EmptyReply(ProviderError):
    """The provider answered, but produced no complete message the tenant can use."""


def _settings():
    base = os.environ.get("LLM_BASE_URL", "").strip().rstrip("/")
    model = os.environ.get("LLM_MODEL", "").strip()
    key = os.environ.get("LLM_API_KEY", "").strip()
    try:
        parsed = urlparse(base)
        host = parsed.hostname
        parsed.port  # Validate the configured port before opening a connection.
    except ValueError:
        raise ProviderError("模型服务地址格式无效。") from None
    if not model or not host or parsed.scheme not in {"http", "https"}:
        raise ProviderError("模型配置不完整。请在后端配置 LLM_BASE_URL 和 LLM_MODEL。")
    if host not in {"localhost", "127.0.0.1", "::1"} and (not key or parsed.scheme != "https"):
        raise ProviderError("远程模型需要 HTTPS 地址和 LLM_API_KEY。")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ProviderError("模型地址应填写服务的 API 根地址，凭据单独配置。")
    return base, host, model, key


def mode():
    try:
        _settings()
    except ProviderError:
        return "unconfigured"
    return "model"


def complete(messages, tools):
    base, host, model, key = _settings()
    payload = {"model": model, "messages": messages}
    if tools:
        payload.update(tools=tools, tool_choice="auto")
    if host == "api.xiaomimimo.com" and model == "mimo-v2.6-flash":
        payload.update(thinking={"type": "disabled"}, max_completion_tokens=2048)
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = request.Request(base + "/chat/completions", data=json.dumps(payload).encode(), headers=headers)
    try:
        deadline = monotonic() + 60
        with request.urlopen(req, timeout=30) as response:
            body = bytearray()
            while chunk := response.read1(65536):
                if monotonic() >= deadline:
                    raise TimeoutError()
                body.extend(chunk)
                if len(body) > 2 * 1024 * 1024:
                    raise ProviderError("模型响应过长，请缩短请求后重试。")
            content = json.loads(body)
        choice = content["choices"][0]
        message = choice["message"]
        if not isinstance(message, dict):
            raise ValueError()
        finish = choice.get("finish_reason")
        if finish == "content_filter":
            raise ProviderError("模型服务限制了这条回复。")
        if finish == "length":
            # A truncated function call can contain incomplete arguments.
            raise EmptyReply("模型回复未完成。")
        body_text = message.get("content")
        if isinstance(body_text, list):
            parts = []
            for part in body_text:
                if not isinstance(part, dict):
                    raise ValueError()
                if part.get("type") == "text":
                    if not isinstance(part.get("text"), str):
                        raise ValueError()
                    parts.append(part["text"])
            body_text = message["content"] = "".join(parts)
        if body_text is not None and not isinstance(body_text, str):
            raise ValueError()
        if not message.get("tool_calls"):
            if finish == "tool_calls" or message.get("function_call"):
                raise ProviderError("模型未返回有效的工具调用，请检查服务的工具调用支持。")
            if not (body_text or "").strip():
                refusal = message.get("refusal")
                if not isinstance(refusal, str) or not refusal.strip():
                    raise EmptyReply("模型没有生成可显示的回复。")
                message["content"] = refusal
        return message
    except error.HTTPError as exc:
        raise ProviderError(f"模型服务返回 HTTP {exc.code}。请检查模型、密钥和工具调用支持。") from None
    except TimeoutError:
        raise ProviderError("模型服务响应超时，请稍后重试。") from None
    except (OSError, HTTPException):
        raise ProviderError("暂时无法连接模型服务。请检查网络和模型地址。") from None
    except (ValueError, KeyError, TypeError, IndexError):
        raise ProviderError("模型服务未返回有效的 Chat Completions 消息。") from None
