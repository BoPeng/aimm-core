# Writing an AI service plugin

An AI service plugin lets aimm rate listings, and write the daily digest's summaries, with
another model provider. aimm does everything that is the same for every service: it writes the
prompt, downloads and shrinks the listing's photo, caches the answers, spaces requests by
`rate_limit`, retries failures, waits as long as a rate-limited service asks, and reads the
rating from the answer. The plugin connects to its service and sends one request.

Real plugins to read: aimm-anthropic (an SDK), aimm-openai (OpenAI and OpenAI-compatible
services; it registers `openai` and `deepseek`), aimm-ollama (a local server, no key). Read
[README.md](README.md) first.

## The classes

```toml
[project.entry-points."aimm_core.ai"]
myai = "aimm_myai:MyAIBackend"
```

| Class | Base class (`aimm_core.ai`) | What it is |
| --- | --- | --- |
| the options of an `[ai.*]` section | `AIConfig` | aimm's options, plus the service's own |
| the service | `AIBackend` | `connect` and `complete`, and guidance for the configure chat |

A complete example, checked against the core with a fake HTTP server (the guidance hooks are
further down):

```python
"""My AI for AI Marketplace Monitor: chat completions over My AI's HTTP API."""

from dataclasses import dataclass
from typing import Any, ClassVar, Dict, List, Mapping, Type

import requests  # type: ignore

from aimm_core.ai import AIBackend, AIConfig, ListingImage
from aimm_core.utils import hilight

API_KEY_ENV = "MYAI_API_KEY"
BASE_URL = "https://api.myai.example/v1"
DEFAULT_TIMEOUT = 120


class MyAIError(RuntimeError):
    """A request My AI did not answer, with the status and response aimm's retries read."""

    def __init__(
        self: "MyAIError", message: str, status_code: int | None = None, response: Any = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response = response


@dataclass
class MyAIConfig(AIConfig):
    """An [ai.*] section of My AI: its key is MYAI_API_KEY unless it sets api_key."""

    api_key_env: ClassVar[str | None] = API_KEY_ENV
    requires_api_key: ClassVar[bool] = True

    temperature: float = 0.2

    def handle_temperature(self: "MyAIConfig") -> None:
        if not isinstance(self.temperature, (int, float)) or not 0 <= self.temperature <= 2:
            raise ValueError(f"AI service {hilight(self.name)} temperature must be 0 to 2.")


class MyAIBackend(AIBackend):
    display_name = "My AI"
    type_description = "My AI's chat models"
    config_class = MyAIConfig
    default_model = "my-model-1"
    config: MyAIConfig

    def connect(self: "MyAIBackend") -> None:
        if self.client is None:
            # no retries here: aimm retries, and spaces requests by rate_limit
            self.client = requests.Session()
            self.client.headers["Authorization"] = f"Bearer {self.config.api_key}"

    def complete(
        self: "MyAIBackend",
        system: str,
        prompt: str,
        image: ListingImage | None = None,
        timeout: float | None = None,
    ) -> str:
        content: Any = prompt
        if image is not None:
            content = [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": image.data_url}},
            ]
        try:
            response = self.client.post(
                f"{self.config.base_url or BASE_URL}/chat/completions",
                json={
                    "model": self.model,
                    "temperature": self.config.temperature,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": content},
                    ],
                },
                timeout=timeout or DEFAULT_TIMEOUT,
            )
        except requests.RequestException as e:
            raise MyAIError(f"My AI could not be reached ({type(e).__name__})") from None
        if not response.ok:
            # status_code and response: a 429 waits as long as Retry-After says
            raise MyAIError(
                f"My AI returned {response.status_code}", response.status_code, response
            )
        data = response.json()
        usage = data.get("usage") or {}
        sent, received = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if isinstance(sent, int) and isinstance(received, int):
            self.last_usage = (sent, received)
        return data["choices"][0]["message"]["content"] or ""
```

With it installed, this section rates listings:

```toml
[ai.myai]               # served by the plugin of that name; the key from MYAI_API_KEY
model = "my-model-1"    # the default
rate_limit = "30/minute"
```

## The options: AIConfig

Every `[ai.*]` section has these options; a subclass adds the service's own (with a
`handle_<option>` each, see [README.md](README.md#sections)).

| Option | Default | Meaning |
| --- | --- | --- |
| `provider` | the section's name | The plugin that serves the section (the type key). |
| `api_key` | `api_key_env` | The key. Only ever `"${VAR}"`, or unset to read `api_key_env`. |
| `model` | the class's `default_model` | The model; read it as `self.model`. |
| `base_url` | `None` | Another address of the service (a proxy, a compatible server). |
| `timeout` | `None` | Seconds a request may take; passed to `complete` as `timeout`. |
| `max_retries` | `10` | Tries of a request before aimm gives up on this service for the listing. |
| `use_images` | `True` | The listing's photos to send: `true` (or `1`) the first one, `false` (or `0`) none, a number up to that many. More than one is sent only to a backend with `multiple_images = True`. |
| `rate_limit` | `None` | The most requests the service accepts, e.g. `"15/minute"`, `"1000/hour"`; aimm spaces requests evenly. |

Two class attributes of the config class handle the key:

| `ClassVar` | Meaning |
| --- | --- |
| `api_key_env` | The environment variable an unset `api_key` is read from (`"MYAI_API_KEY"`). |
| `requires_api_key` | Whether the service needs a key: an enabled section without one is an error that tells the user to set the variable. |

A section that sends requests elsewhere (`base_url`) should usually not take the default key,
which belongs to the default server; aimm-anthropic refuses a `base_url` without its own
`api_key` in its `handle_api_key`.

## The service: AIBackend

| Class attribute | Default | Meaning |
| --- | --- | --- |
| `config_class` | `AIConfig` | The options. |
| `default_model` | `None` | The model of a section that names none. `None` makes `model` required in practice (aimm-ollama checks it in `handle_model`). |
| `display_name`, `type_description` | `""` | How aimm and the configure chat name it. |
| `is_default` | `False` | The provider of a section that names none when several are installed. |
| `image_max_side` | `800` | The longest side, in pixels, of the photo aimm sends. aimm-anthropic uses 400 to keep a photo's tokens down. |
| `multiple_images` | `False` | Whether `complete` takes `images`, more photos of the listing. Without it only the first photo is sent, whatever `use_images` says. |
| `thread_safe` | `False` | Whether one instance may be called from several threads at once. |

The engine makes the instance as `cls(config=config, logger=logger)`: keep that signature if you
override `__init__`. The instance has `self.config`, `self.logger` (may be `None`),
`self.client` (`None` until `connect` sets it) and `self.model` (the section's model, else
`default_model`). One instance serves every tenant whose `[ai.*]` section is the same, one
request at a time unless `thread_safe`.

### connect

`connect()` is called before every request. Make the client if `self.client` is `None`, and do
nothing otherwise. After a failed request aimm sets `self.client = None`, so the next try
connects again.

**Turn off the client's own retries** (`max_retries=0` for the OpenAI and Anthropic SDKs): every
request must go through aimm's rate limiting and retries, or a retry storm hides from both.
Import an SDK inside `connect`, not at module level: every `aimm` command loads every plugin.

### complete

`complete(system, prompt, image=None, timeout=None, images=())` sends one request and returns the answer as
text:

| Argument | Meaning |
| --- | --- |
| `system` | The system prompt. |
| `prompt` | The user's message. When there is a photo, it already says so. |
| `image` | The listing's photo, a `ListingImage`, or `None`. |
| `timeout` | The longest the request may take, in seconds; `None` for the service's default. Use a default of your own, never none at all. |
| `images` | Further photos of the listing, after `image`. Only a backend with `multiple_images = True` is given the argument, and only when `use_images` is a number above 1; attach them the way you attach `image`. |

`ListingImage` has `media_type` (`"image/jpeg"`), `data` (base64) and `data_url`
(`data:image/jpeg;base64,...`). aimm downloads the photo and sends it as data, because
marketplace photo URLs expire and not every service fetches URLs. Put it in the request the way
your service takes images (aimm-anthropic as a base64 `image` block, aimm-openai and
aimm-ollama as an `image_url` with `data_url`).

Return the model's text only: no reasoning, no thinking blocks. aimm reads the rating from it.

### Token usage

Set `self.last_usage = (input_tokens, output_tokens)` when the service reports them; aimm resets
it before each request and adds it to the debug log line of the answer.

## What aimm does around complete

When a listing is rated (`AIBackend.evaluate`, which you do not override):

1. The prompt is written (`get_prompt`): what the user wants, the listing, the seller, and how
   to answer: a last line `Rating <1-5>: <summary>`.
2. A cached answer for the same listing, item and prompt options is used if there is one.
3. The photos are downloaded, as many as `use_images` asks for (the listing's `image`, then its
   `images`); a photo that cannot be downloaded is left out.
4. Each try: `connect()`, the wait for `rate_limit`, then `complete(...)`.
5. The answer is parsed (`parse_answer`). An answer without a rating is an error: aimm moves
   on to the item's next AI section.

The item's `ai` option lists the sections to try, in order (every enabled `[ai.*]` section by
default). If none answers, the listing is still notified, marked "Not evaluated by AI".

The daily digest calls `summarize(prompt)`: a short free-form answer through the same
`connect` and `complete` (no photo), tried twice with a 60-second timeout. A summary that fails
is left out of the digest.

## Errors and retries

`complete` raises on failure. What aimm does next depends on the exception:

| The error | aimm |
| --- | --- |
| has `status_code` 429 (on itself, or on its `response`) | waits as long as the response's `retry-after-ms` or `retry-after` header says (seconds or an HTTP date; 5 seconds without one), then tries again. A wait longer than 300 seconds (a used-up daily quota) gives up on this service for the listing. |
| anything else, with photos | tries once more without any photo (the model may not read images); this try is not counted. |
| anything else | waits 5 seconds and tries again, up to `max_retries` tries. |

So:

- **Give your exceptions `status_code` and `response`** (the response must have `headers`).
  `requests.HTTPError` and the OpenAI and Anthropic SDKs' errors already do. Without them, a
  rate-limited request is retried every 5 seconds instead of when the service asks.
- **Take the key out of every message.** SDK errors may quote the request; aimm-anthropic and
  aimm-openai raise their own `RequestError` with the key replaced, keeping `status_code` and
  `response`, and `from None` so the original is not chained into the log.
- Raise a clear message for errors the user can fix, with a hint: aimm-ollama says "Is the
  model pulled? Run ollama pull ..." on a 404, and "Is Ollama running?" when it cannot connect.
- Check what you can when the section is parsed (`handle_api_key`, `handle_model`), so that a
  mistake is a configuration error rather than failed requests: aimm retries every error but a
  429 the same way, a wrong key included.

## The configure chat

An AI service teaches aimm-configure about itself with class methods that return plain data
(see [README.md](README.md#the-configure-chat-and-mcp)):

```python
@classmethod
def starter_config(cls: Type["MyAIBackend"], provider: str = "") -> str:
    return (
        f"[ai.{provider or 'myai'}]\n"
        f'# api_key = "${{{API_KEY_ENV}}}"   # the default\n'
        f'model = "{cls.default_model}"\n'
    )

@classmethod
def option_help(cls: Type["MyAIBackend"]) -> Mapping[str, Any]:
    return {
        "model": f"The My AI model; {cls.default_model} by default. Use myai.list_models.",
        "api_key": {
            "determine": f"By default the environment variable {API_KEY_ENV}.",
            "format": f'"${{{API_KEY_ENV}}}"',
            "secret": True,
        },
        "temperature": "0 to 2; 0.2 by default, for steady ratings.",
    }

@classmethod
def playbook(cls: Type["MyAIBackend"], kind: str) -> str:
    if kind != "ai":
        return ""
    return (
        f"My AI needs an API key in the environment variable {API_KEY_ENV}; never ask "
        "for the key itself. myai.list_models lists the models, and fails if the key "
        "is refused, so it also checks the key."
    )

@classmethod
def configure_tools(cls: Type["MyAIBackend"], provider: str) -> List[Dict[str, Any]]:
    return [
        {
            "name": "list_models",
            "help": "The models the section's key may use, for the model option.",
            "args": {"match": "(optional) part of a model name"},
            "run": list_models,
        }
    ]
```

`starter_config` gets the provider's name; `playbook` and `configure_tools` are not methods of
`AIBackend`, aimm-configure looks for them on the class. A tool's `run(section, **args)` gets
the section's values in effect, with `${VAR}` read, and returns plain data:

```python
def list_models(section: Mapping[str, Any], match: str = "") -> Dict[str, Any]:
    """The models of the key (read-only); ``section`` has the section's values, ${VAR} read."""
    import os

    key = section.get("api_key") or os.environ.get(API_KEY_ENV)
    if not key:
        raise ValueError(f"No My AI key: set the environment variable {API_KEY_ENV}.")
    response = requests.get(
        f"{section.get('base_url') or BASE_URL}/models",
        headers={"Authorization": f"Bearer {key}"},
        timeout=30,
    )
    if not response.ok:
        raise RuntimeError(f"My AI returned {response.status_code}")
    models = [m["id"] for m in response.json()["data"] if match.lower() in m["id"].lower()]
    return {"models": models}
```

A `list_models` tool is the most useful one an AI service can have: the chat picks a model that
exists, and a refused key shows at once. aimm-anthropic's also says which models take images and
which effort levels each takes; aimm-ollama adds `show_model`.

## Testing

Run the engine with the demo marketplace and channel and your service, with the HTTP calls
faked. A test checked against the core:

```python
async def test_ai_example_through_the_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    install_demo_providers(monkeypatch)
    # in the plugin's own tests, its entry point registers it; here, for one test
    monkeypatch.setitem(supported_ai_backends, "myai", aimm_myai.MyAIBackend)
    monkeypatch.setenv("MYAI_API_KEY", "k-123")
    calls: List[Dict[str, Any]] = []

    def post(self: Any, url: str, json: Any = None, timeout: Any = None) -> FakeResponse:
        calls.append({"url": url, "json": json, "auth": self.headers["Authorization"]})
        if len(calls) == 1:
            return FakeResponse(429, headers={"retry-after": "0"})
        return FakeResponse(
            200,
            {
                "choices": [{"message": {"content": "Rating 5: Great deal."}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 4},
            },
        )

    monkeypatch.setattr(requests.Session, "post", post)
    base = {
        "marketplace": {"demo": {"search_city": "houston"}},
        "ai": {"myai": {"use_images": False}},
        "notification": {"phone": {"type": "demo", "demo_token": "t"}},
        "item": {"bike": {"search_phrases": "bike"}},
        "user": {"demo_chat": "me"},
    }
    engine = Engine(MemorySource(base), EngineOptions(**FAST), store=MemoryStore())
    engine.open()
    for marketplace in engine.instances(DemoMarketplace):
        marketplace.results = {"bike": [demo_listing("1")]}
        marketplace.details = {"1": demo_listing("1", description="Good.", seller="Pat")}
    await engine.start()
    await engine.drain()
    # the 429 was retried after Retry-After, and the answer parsed
    assert len(calls) == 2 and calls[1]["auth"] == "Bearer k-123"
    [ai] = engine.instances(aimm_myai.MyAIBackend)
    assert ai.last_usage == (10, 4)
    records = list(iter_evaluations(engine.tenants["default"].store))
    assert [(r.stage, r.rating) for r in records] == [(NOTIFIED, 5)]
    await engine.stop()
```

`FakeResponse` is a small class with `status_code`, `ok`, `headers`, `text` and `json()`.
`engine.open()` builds the tenants (and their instances) without running anything, so the test
can fill the demo marketplace first. `retry_after(error)` from `aimm_core.ai`
tells, in a unit test, whether your errors carry what aimm needs:

```python
error = aimm_myai.MyAIError("x", 429, FakeResponse(429, headers={"retry-after": "7"}))
assert retry_after(error) == 7
```

## Checklist

- [ ] The entry point under `aimm_core.ai`, named after the provider.
- [ ] An `AIConfig` subclass with `api_key_env` and `requires_api_key`, and a `handle_<option>`
      for each option of its own.
- [ ] `connect` makes the client once, without client-side retries; heavy imports inside it.
- [ ] `complete` sends the photo when given, uses `timeout` (with a default), sets
      `last_usage`, returns the answer's text.
- [ ] Errors carry `status_code` and `response`, and never the key.
- [ ] `default_model`, `display_name`, `type_description`, `starter_config`, `option_help`,
      `playbook("ai")`, and a `list_models` tool.
- [ ] A test of an engine run with a faked service, including a 429.
