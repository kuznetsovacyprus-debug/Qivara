from dataclasses import dataclass, field


@dataclass
class AIMessage:
    role: str  # user | assistant
    content: str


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


@dataclass
class ProviderConfig:
    name: str
    kind: str
    base_url: str | None
    api_key: str | None
    timeout: float
    extra: dict


class ProviderAdapter:
    kind: str = "base"
    is_mock: bool = False

    def complete(self, cfg: ProviderConfig, model_name: str, req: AIRequest, body_params: dict,
                 max_tokens: int) -> AIResponse:
        raise NotImplementedError
