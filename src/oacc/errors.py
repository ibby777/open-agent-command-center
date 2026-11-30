"""Exception hierarchy. Every refusal by the runtime is a subclass of OaccError."""


class OaccError(Exception):
    """Base class for all runtime errors."""


class ConfigError(OaccError):
    pass


class Halted(OaccError):
    """The kill switch (pause / stop / security stop) blocks this action."""


class IntegrityError(OaccError):
    """Pinned policy/config files changed since the owner last pinned them."""


class PolicyDenied(OaccError):
    pass


class ApprovalRequired(OaccError):
    def __init__(self, approval_id: str, message: str):
        super().__init__(message)
        self.approval_id = approval_id


class ApprovalError(OaccError):
    pass


class BudgetExceeded(OaccError):
    pass


class BudgetSuspended(BudgetExceeded):
    """Non-essential billable work suspended near a cap."""


class MissionError(OaccError):
    pass


class DelegationError(MissionError):
    pass


class ExecutionTimeout(OaccError):
    pass


class ProviderError(OaccError):
    def __init__(self, message: str, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status, self.retryable = status, retryable
