#!/usr/bin/env python3
"""Standard-library client and command-line interface for the Hinoki chat API."""

import argparse
import json
import os
import sys
import time
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence
from urllib.error import HTTPError
from urllib.request import Request, urlopen


DEFAULT_BASE_URL = "http://127.0.0.1:8789/v1"
DEFAULT_MODEL = "hinoki-offensive"


class HinokiError(Exception):
    """An API or client-side request error with its parsed response body."""

    def __init__(
        self,
        status: Optional[int],
        body: Any,
        message: Optional[str] = None,
    ) -> None:
        self.status = status
        self.body = body
        error = body.get("error", {}) if isinstance(body, dict) else {}
        self.error_type = error.get("type") if isinstance(error, dict) else None
        self.type = self.error_type
        if message is None:
            message = error.get("message") if isinstance(error, dict) else None
        super().__init__(message or "Hinoki API request failed")


def _parse_body(data: bytes) -> Any:
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"raw": data.decode("utf-8", errors="replace")}


class ChatStream(Iterator[Dict[str, str]]):
    """Iterator of streamed deltas, with accumulated output and completion state."""

    def __init__(self, response: Any) -> None:
        self._response = response
        self._lines = iter(response)
        self._closed = False
        self.done = False
        self.text = ""
        self.reasoning = ""
        self.model: Optional[str] = None
        self.usage: Optional[Dict[str, Any]] = None
        self.finish_reason: Optional[str] = None

    def __iter__(self) -> "ChatStream":
        return self

    def __next__(self) -> Dict[str, str]:
        if self._closed:
            raise StopIteration

        for raw_line in self._lines:
            line = raw_line.decode("utf-8").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                self._finish()
                raise StopIteration
            if not data:
                continue

            chunk = json.loads(data)
            self.model = chunk.get("model", self.model)
            if "usage" in chunk:
                self.usage = chunk["usage"]
            choices = chunk.get("choices", [])
            if not choices:
                continue
            choice = choices[0]
            delta = choice.get("delta", {})
            text = delta.get("content") or ""
            reasoning = delta.get("reasoning_content") or ""
            self.text += text
            self.reasoning += reasoning
            if choice.get("finish_reason") is not None:
                self.finish_reason = choice["finish_reason"]
            if text or reasoning:
                return {"text": text, "reasoning": reasoning}

        self._finish()
        raise StopIteration

    def _finish(self) -> None:
        if not self._closed:
            self._closed = True
            self.done = True
            self._response.close()


class HinokiClient:
    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout: float = 60.0,
    ) -> None:
        self.base_url = (
            base_url or os.environ.get("HINOKI_BASE_URL") or DEFAULT_BASE_URL
        ).rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("HINOKI_API_KEY")
        self.model = (
            model
            if model is not None
            else os.environ.get("HINOKI_MODEL") or DEFAULT_MODEL
        )
        self.timeout = timeout

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        stream: bool = False,
        model: Optional[str] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> Any:
        if not messages:
            body = {
                "error": {
                    "type": "invalid_request_error",
                    "message": "messages must be a non-empty list",
                }
            }
            raise HinokiError(None, body)

        payload: Dict[str, Any] = {
            "model": model if model is not None else self.model,
            "messages": list(messages),
        }
        if stream:
            payload["stream"] = True
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        request = Request(
            self.base_url + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )

        response = self._open_with_retries(request)
        if stream:
            return ChatStream(response)
        try:
            result = _parse_body(response.read())
        finally:
            response.close()

        choice = result["choices"][0]
        message = choice["message"]
        return {
            "text": message.get("content") or "",
            "reasoning": message.get("reasoning_content") or "",
            "model": result.get("model"),
            "usage": result.get("usage"),
            "finish_reason": choice.get("finish_reason"),
        }

    def complete(
        self,
        prompt: str,
        system: Optional[str] = None,
        **kwargs: Any,
    ) -> Any:
        messages: List[Dict[str, str]] = []
        if system is not None:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        return self.chat(messages, **kwargs)

    def _open_with_retries(self, request: Request) -> Any:
        for attempt in range(3):
            try:
                return urlopen(request, timeout=self.timeout)
            except HTTPError as error:
                body = _parse_body(error.read())
                if error.code == 429 or 500 <= error.code <= 599:
                    if attempt < 2:
                        time.sleep(0.1 * (2**attempt))
                        continue
                raise HinokiError(error.code, body) from error
        raise RuntimeError("unreachable")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Send a prompt to the Hinoki chat API.")
    parser.add_argument("prompt", nargs="*", help="prompt text; reads stdin if omitted")
    parser.add_argument("--stream", action="store_true", help="stream the response")
    parser.add_argument(
        "--reasoning", action="store_true", help="also print reasoning separately to stderr"
    )
    parser.add_argument("--json", action="store_true", help="print the complete response as JSON")
    parser.add_argument("--model", help="model name")
    parser.add_argument("--max-tokens", type=int, help="maximum tokens")
    parser.add_argument("--temperature", type=float, help="sampling temperature")
    args = parser.parse_args(argv)

    prompt = " ".join(args.prompt) if args.prompt else sys.stdin.read()
    if not prompt:
        parser.error("provide a prompt argument or pipe prompt text on stdin")

    client = HinokiClient()
    options = {
        "model": args.model,
        "max_tokens": args.max_tokens,
        "temperature": args.temperature,
    }

    if args.stream:
        stream = client.complete(prompt, stream=True, **options)
        for delta in stream:
            if args.json:
                continue
            if delta["text"]:
                print(delta["text"], end="", flush=True)
            if args.reasoning and delta["reasoning"]:
                print(delta["reasoning"], end="", file=sys.stderr, flush=True)
        if args.json:
            print(
                json.dumps(
                    {
                        "text": stream.text,
                        "reasoning": stream.reasoning,
                        "model": stream.model,
                        "usage": stream.usage,
                        "finish_reason": stream.finish_reason,
                    }
                )
            )
        else:
            print()
            if args.reasoning:
                print(file=sys.stderr)
        return 0

    result = client.complete(prompt, **options)
    if args.json:
        print(json.dumps(result))
    else:
        print(result["text"])
        if args.reasoning and result["reasoning"]:
            print(result["reasoning"], file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
