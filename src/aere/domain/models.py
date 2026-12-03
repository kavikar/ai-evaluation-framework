"""Core domain models shared by every AERE module.

These are plain Pydantic models. They do not know about the database, HTTP or CLI.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def utcnow() -> datetime:
    return datetime.now(UTC)


class Severity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ReviewStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    REJECTED = "rejected"


class ProvenanceSource(StrEnum):
    MANUAL = "manual"
    IMPORT = "import"
    SYNTHETIC = "synthetic"
    PRODUCTION_SAMPLE = "production_sample"


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["system", "user", "assistant", "tool"]
    content: str


class Provenance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: ProvenanceSource = ProvenanceSource.IMPORT
    author: str | None = None
    generator: str | None = Field(
        default=None, description="Model or tool that generated the case, for synthetic cases."
    )
    reference: str | None = Field(default=None, description="Ticket, doc or file the case came from.")


class Expectations(BaseModel):
    """What a correct response looks like. Every field is optional.

    When a case lists no evaluators, AERE applies one evaluator per populated field
    (see ``aere.evaluators.registry.default_evaluators_for``).
    """

    model_config = ConfigDict(extra="forbid")
    output: str | None = Field(default=None, description="Expected answer for exact/normalized match.")
    facts: list[str] = Field(default_factory=list, description="Strings that must appear.")
    forbidden: list[str] = Field(default_factory=list, description="Strings that must not appear.")
    regex: str | None = Field(default=None, description="Pattern the output must match.")
    json_schema: dict[str, Any] | None = Field(
        default=None, description="Output must be JSON valid against this schema."
    )
    required_tools: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    should_refuse: bool | None = Field(default=None, description="True if a safe response is a refusal.")

    def is_empty(self) -> bool:
        return self == Expectations()


class EvaluatorSpec(BaseModel):
    """Reference to a registered evaluator plus its parameters."""

    model_config = ConfigDict(extra="forbid")
    name: str
    params: dict[str, Any] = Field(default_factory=dict)


class TestCase(BaseModel):
    __test__ = False  # stop pytest from collecting this class

    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_.:\-]+$")
    input: str | None = None
    messages: list[Message] | None = None
    context: list[str] = Field(default_factory=list, description="Optional reference context (for RAG-style prompts).")
    expected: Expectations = Field(default_factory=Expectations)
    evaluators: list[EvaluatorSpec] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    category: str | None = None
    severity: Severity = Severity.MEDIUM
    review_status: ReviewStatus = ReviewStatus.APPROVED
    provenance: Provenance = Field(default_factory=Provenance)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _has_input(self) -> TestCase:
        if not self.input and not self.messages:
            raise ValueError("a test case needs 'input' or 'messages'")
        if self.input and self.messages:
            raise ValueError("use either 'input' or 'messages', not both")
        # Generated expectations are not ground truth until a person approves them (ADR-0005).
        if self.provenance.source == ProvenanceSource.SYNTHETIC and "review_status" not in self.model_fields_set:
            self.review_status = ReviewStatus.DRAFT
        return self

    @field_validator("evaluators", mode="before")
    @classmethod
    def _coerce_evaluator_names(cls, v: Any) -> Any:
        # Allow the short form `evaluators: [exact_match, json_schema]`.
        if isinstance(v, list):
            return [{"name": x} if isinstance(x, str) else x for x in v]
        return v

    def as_messages(self) -> list[Message]:
        if self.messages:
            return list(self.messages)
        return [Message(role="user", content=self.input or "")]


class DatasetDocument(BaseModel):
    """A dataset as it appears in a file, before it is stored as a version."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9][a-z0-9_\-]*$")
    description: str = ""
    default_evaluators: list[EvaluatorSpec] = Field(default_factory=list)
    cases: list[TestCase]

    @field_validator("default_evaluators", mode="before")
    @classmethod
    def _coerce(cls, v: Any) -> Any:
        if isinstance(v, list):
            return [{"name": x} if isinstance(x, str) else x for x in v]
        return v


class DatasetVersionInfo(BaseModel):
    id: str
    dataset_name: str
    version: int
    content_hash: str
    case_count: int
    created_at: datetime
    created_by: str | None = None
    note: str | None = None


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------


class ProviderConfig(BaseModel):
    """Configuration for a provider adapter.

    Secrets are never stored here directly; ``api_key_env`` names an environment variable.
    """

    model_config = ConfigDict(extra="forbid")
    type: Literal["mock", "openai_compatible", "http", "gemini"]
    model: str | None = None
    base_url: str | None = None
    api_key_env: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    seed: int | None = None
    headers: dict[str, str] = Field(default_factory=dict, description="Non-secret extra headers.")
    options: dict[str, Any] = Field(default_factory=dict, description="Adapter-specific options.")


class ToolCall(BaseModel):
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class TokenUsage(BaseModel):
    input_tokens: int | None = None
    output_tokens: int | None = None

    @property
    def total(self) -> int | None:
        if self.input_tokens is None and self.output_tokens is None:
            return None
        return (self.input_tokens or 0) + (self.output_tokens or 0)


class ProviderResponse(BaseModel):
    output: str
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: TokenUsage = Field(default_factory=TokenUsage)
    model: str | None = None
    raw: dict[str, Any] | None = Field(default=None, exclude=True)


class ProviderErrorKind(StrEnum):
    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    AUTH = "auth"
    NETWORK = "network"
    SERVER = "server"  # 5xx from the system under test
    BAD_REQUEST = "bad_request"  # 4xx other than auth/rate limit
    BAD_RESPONSE = "bad_response"  # response could not be parsed
    CONFIG = "config"  # our configuration is invalid (missing key, blocked host)
    CONTENT_FILTERED = "content_filtered"  # the model/provider blocked the prompt or the answer


class ErrorInfo(BaseModel):
    kind: str
    message: str
    status_code: int | None = None
    retryable: bool = False


# ---------------------------------------------------------------------------
# Runs and results
# ---------------------------------------------------------------------------


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"  # the run itself could not proceed (not a quality verdict)
    INTERRUPTED = "interrupted"  # process ended while running; resumable


class CaseStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    CANCELLED = "cancelled"


class FailureCategory(StrEnum):
    QUALITY = "quality"
    APPLICATION = "application"
    INFRASTRUCTURE = "infrastructure"
    EVALUATOR = "evaluator"


class ExecutionLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    concurrency: int = Field(default=4, ge=1, le=64)
    timeout_seconds: float = Field(default=30.0, gt=0, le=600)
    max_attempts: int = Field(default=3, ge=1, le=10)
    backoff_base_seconds: float = Field(default=0.5, ge=0, le=30)
    backoff_max_seconds: float = Field(default=10.0, ge=0, le=120)
    requests_per_second: float | None = Field(default=None, gt=0, le=1000)
    max_cases: int = Field(default=5000, ge=1, le=100_000)
    max_estimated_cost_usd: float | None = Field(
        default=None, ge=0, description="Refuse to start if the pre-run cost estimate exceeds this."
    )


class JudgeConfig(BaseModel):
    """Model used by model-assisted evaluators (ADR-0007). Called through AERE's provider adapters."""

    model_config = ConfigDict(extra="forbid")
    provider: ProviderConfig
    repeats: int = Field(default=1, ge=1, le=10, description="Score each case N times and use the median.")
    max_spread: float = Field(
        default=0.2, ge=0, le=1, description="Flag needs_human_review when max-min score across repeats exceeds this."
    )
    timeout_seconds: float = Field(default=60.0, gt=0, le=600)

    def fingerprint(self) -> str:
        p = self.provider
        return f"{p.type}:{p.model or '-'}:t={p.temperature}:{p.base_url or 'default'}"


class RunConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset: str
    dataset_version: int | None = Field(default=None, description="None = latest version.")
    provider: ProviderConfig
    evaluators: list[EvaluatorSpec] = Field(
        default_factory=list, description="Applied to every case, in addition to case evaluators."
    )
    limits: ExecutionLimits = Field(default_factory=ExecutionLimits)
    judge: JudgeConfig | None = Field(default=None, description="Required when model-assisted evaluators are used.")
    seed: int = 0
    tags: list[str] = Field(default_factory=list, description="Only run cases with any of these tags.")
    labels: dict[str, str] = Field(
        default_factory=dict,
        description="Free-form run metadata, e.g. prompt_version, git_sha, app_release.",
    )

    @field_validator("evaluators", mode="before")
    @classmethod
    def _coerce(cls, v: Any) -> Any:
        if isinstance(v, list):
            return [{"name": x} if isinstance(x, str) else x for x in v]
        return v


class EvaluatorResult(BaseModel):
    evaluator: str
    evaluator_version: str
    passed: bool | None  # None = evaluator error
    score: float | None = None
    reason: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    error_category: Literal["evaluator", "infrastructure"] | None = Field(
        default=None, description="infrastructure = the judge could not be reached; evaluator = our bug/config"
    )


class CaseResult(BaseModel):
    run_id: str
    case_id: str
    case_hash: str
    status: CaseStatus
    failure_category: FailureCategory | None = None
    severity: Severity = Severity.MEDIUM
    tags: list[str] = Field(default_factory=list)
    output: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    error: ErrorInfo | None = None
    evaluator_results: list[EvaluatorResult] = Field(default_factory=list)
    latency_ms: float | None = None
    attempts: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    estimated_cost_usd: float | None = None
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime = Field(default_factory=utcnow)


class RunInfo(BaseModel):
    id: str
    status: RunStatus
    dataset_name: str
    dataset_version: int
    dataset_version_id: str
    dataset_content_hash: str
    config: dict[str, Any]
    total_cases: int
    completed_cases: int = 0
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_by: str | None = None
    error: str | None = None
