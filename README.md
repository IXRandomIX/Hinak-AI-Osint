# Hinoki Chat API Client

A small Python 3.9+ client and CLI for the Hinoki chat API. The HTTP client uses
only the Python standard library.

## Quickstart

Install the CLI from a checkout:

```sh
python -m pip install .
hinoki "Give me a short greeting."
```

Or use the client directly:

```python
from hinoki_client import HinokiClient

client = HinokiClient()
reply = client.complete("Give me a short greeting.", system="Be concise.")
print(reply["text"])
```

Run tests with:

```sh
python -m unittest discover -s tests -v
```

## CLI

```text
hinoki "prompt" [--stream] [--reasoning] [--json] [--model MODEL]
               [--max-tokens N] [--temperature FLOAT]
```

When no prompt argument is supplied, the CLI reads the prompt from stdin:

```sh
printf 'Summarize this sentence.' | hinoki
```

By default, the CLI prints the answer only. `--reasoning` prints reasoning
separately to stderr; it is never appended to the answer. `--json` prints the
structured response, including separate `text` and `reasoning` fields.

## Environment

| Variable | Default | Description |
| --- | --- | --- |
| `HINOKI_BASE_URL` | `http://127.0.0.1:8789/v1` | API base URL |
| `HINOKI_API_KEY` | unset | Optional bearer token; sent only when set |
| `HINOKI_MODEL` | `hinoki-offensive` | Model value included in requests |

Pass `base_url`, `api_key`, or `model` to `HinokiClient` to override the
corresponding environment value.

## API behavior

- The client sends `POST {base_url}/chat/completions`; it does not call
  `/models`.
- The service currently accepts requests without authorization and accepts
  arbitrary model names. The client still sends `Authorization: Bearer ...`
  when an API key is configured, so a proxy can enforce it.
- Responses identify the model as `hinoki/hinoki-offensive-one`, regardless
  of the requested model.
- Non-streaming assistant messages may include `reasoning_content`. It is
  returned separately from `content`; the client never concatenates them.
- Streaming uses SSE `data:` events and `[DONE]`. The iterator yields separate
  `text` and `reasoning` deltas and accumulates them as `.text` and
  `.reasoning`; `.done` indicates completion.
- Empty message lists are rejected locally with `HinokiError` and
  `error_type == "invalid_request_error"`.
- Usage includes reasoning tokens, so token totals may exceed the visible
  answer.
- HTTP 429 and 5xx responses are retried twice with backoff. Other HTTP errors
  are surfaced immediately as `HinokiError`, which carries `status`, `type`
  (also available as `error_type`), and the parsed response `body`.

## Loopback and tunnels

The default URL uses loopback, so the client must run on the machine where the
Hinoki service is listening, or connect through a tunnel. For example, an SSH
local forward can make a remote service available at the default local URL:

```sh
ssh -L 8789:127.0.0.1:8789 user@server
```

For another local port or an approved proxy, set `HINOKI_BASE_URL`. Avoid
exposing the service directly to an untrusted network; its current endpoint
does not enforce authorization by itself.