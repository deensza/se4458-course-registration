"""Error taxonomy shared by the Lambda functions and the state machines.

Step Functions sees the exception *class name* as the error name, so the
Retry/Catch blocks in statemachines/*.asl.json refer to these classes by name.
"""


class TransientServiceError(Exception):
    """A dependency is temporarily unavailable. Step Functions retries it."""


class PermanentServiceError(Exception):
    """Retrying cannot help. Step Functions routes it to the failure handler."""


class EnrolmentConflictError(Exception):
    """Data changed between planning and committing. The workflow re-evaluates."""
