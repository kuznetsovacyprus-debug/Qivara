from dataclasses import dataclass, field


@dataclass
class AIMessage:
    role: str  # user | assistant
    content: str
    images: list[str] = field(default_factory=list)  # image URLs or data: URLs (multimodal models only)


@dataclass
class AIRequest:
    task_type: str
    messages: list[AIMessage]
    system: str | None = None
    max_output_tokens: int | None = None
    json_mode: bool = False
    params: dict = field(default_factory=dict)  # per-call overrides merged over model/route params
    novel_id: object | None = None
    chapter_id: object | None = None
    locale: str | None = None
    job_id: object | None = None
    prompt_version: str | None = None
    reasoning: str | None = None  # default | off | on; overrides the route's setting
    operation: str = "chat"  # chat | embed | image
    inputs: list[str] = field(default_factory=list)  # embed: texts; image: one prompt per image
    image_size: str | None = None  # image: e.g. "1536x1024"
    use_cache: bool = True  # an identical settled request may be answered from the response cache
    adapter: str | None = None  # "mt": built by the specialized MT adapter (official templates); else general LLM
    # extra cost limits by scope ("lab_phase:<id>" -> max USD): checked atomically with the budgets against
    # reserved + settled + unknown ledger rows of that scope
    scope_limits: dict = field(default_factory=dict)
    # authorize spending on the cost upper bound (input bytes, max output tokens at the highest output rate); a paid
    # request without an output limit is refused. Always on for purpose "benchmark" and for scoped requests
    strict_budget: bool = False


@dataclass
class AIResponse:
    text: str
    input_tokens: int
    output_tokens: int
    model_name: str
    provider_name: str
    stop_reason: str | None = None
    latency_ms: int = 0
    cached_input_tokens: int = 0
    cost: float = 0.0
    currency: str = "USD"
    is_mock: bool = False
    ledger_id: object | None = None
    embeddings: list | None = None  # embed: one vector per input
    images: list | None = None  # image: PNG/JPEG bytes per prompt
    units: int = 0  # image: number of images billed
    reasoning_tokens: int = 0  # thinking tokens, as reported by the provider (part of output for most APIs)
    usage_reported: bool = True  # False when the provider sent no usage: cost then rests on our estimate
    from_cache: bool = False  # answered from the response cache: nothing sent, nothing billed


@dataclass
class ProviderConfig:
    name: str
    kind: str
    base_url: str | None
    api_key: str | None
    timeout: float
    extra: dict
    auth_type: str = "bearer"  # bearer | x-api-key | x-goog-api-key | none (OpenAI-compatible APIs)


class ProviderAdapter:
    kind: str = "base"
    is_mock: bool = False

    def complete(self, cfg: ProviderConfig, model_name: str, req: AIRequest, body_params: dict,
                 max_tokens: int) -> AIResponse:
        raise NotImplementedError

    def embed(self, cfg: ProviderConfig, model_name: str, req: AIRequest, body_params: dict) -> AIResponse:
        from app.core.errors import ProviderError

        raise ProviderError(f"{self.kind} provider has no embeddings support here", code="unsupported")

    def image(self, cfg: ProviderConfig, model_name: str, req: AIRequest, body_params: dict) -> AIResponse:
        from app.core.errors import ProviderError

        raise ProviderError(f"{self.kind} provider has no image generation support here", code="unsupported")
