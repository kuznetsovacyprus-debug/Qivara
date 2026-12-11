class FactoryError(Exception):
    """Base error. `retryable` tells the job engine whether a retry may help."""

    code = "factory_error"
    retryable = False

    def __init__(self, message: str, *, code: str | None = None, retryable: bool | None = None, details=None):
        super().__init__(message)
        if code:
            self.code = code
        if retryable is not None:
            self.retryable = retryable
        self.details = details or {}


class NotFound(FactoryError):
    code = "not_found"


class Conflict(FactoryError):
    code = "conflict"


class PermissionDenied(FactoryError):
    code = "permission_denied"


class ValidationFailed(FactoryError):
    code = "validation_failed"


class BudgetExceeded(FactoryError):
    code = "budget_exceeded"


class ProviderError(FactoryError):
    code = "provider_error"


class AIHeld(FactoryError):
    """AI calls are paused or stopped by the kill switch: the job waits in the queue, no attempt is used."""

    retryable = True


class LiveCallsDisabled(FactoryError):
    code = "ai_live_calls_disabled"


class FetchBlocked(FactoryError):
    """Fetch refused by policy (SSRF, robots, not-allowed source, captcha/paywall detected)."""

    code = "fetch_blocked"


class FetchFailed(FactoryError):
    code = "fetch_failed"
    retryable = True


class RightsViolation(FactoryError):
    code = "rights_violation"


class JobCancelled(FactoryError):
    code = "job_cancelled"
