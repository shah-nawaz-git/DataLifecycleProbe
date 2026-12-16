class ProbeError(Exception):
    """Base error for the probe."""


class ContractError(ProbeError):
    """The contract is invalid."""


class VariableError(ContractError):
    """Variable resolution or rendering failed."""


class SafetyRefusal(ProbeError):
    """An operation was refused by a safety policy."""


class ExecutionError(ProbeError):
    """A runtime operation failed."""


class UnexpectedStatusError(ExecutionError):
    """An HTTP response had an unexpected status."""

    def __init__(self, status_code: int, excerpt: str) -> None:
        self.status_code = status_code
        self.excerpt = excerpt
        super().__init__(f"unexpected HTTP status {status_code}: {excerpt}")
