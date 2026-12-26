"""Handler wrapper: structured logs, error classification, fault injection."""
import functools
import json
import time

from botocore.exceptions import (
    ClientError,
    ConnectionError as BotoConnectionError,
    HTTPClientError,
)

from .errors import (
    EnrolmentConflictError,
    PermanentServiceError,
    TransientServiceError,
)

TRANSIENT_AWS_CODES = {
    "InternalError",
    "InternalServerError",
    "LimitExceededException",
    "ProvisionedThroughputExceededException",
    "RequestLimitExceeded",
    "RequestTimeout",
    "ServiceUnavailable",
    "SlowDown",
    "ThrottlingException",
    "Throttling",
    "TransactionConflictException",
    "TransactionInProgressException",
}


def log(level, message, **fields):
    print(json.dumps({"level": level, "message": message, **fields}, default=str))


def is_transient(error):
    if isinstance(error, (BotoConnectionError, HTTPClientError)):
        return True
    if isinstance(error, ClientError):
        status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        return error.response["Error"]["Code"] in TRANSIENT_AWS_CODES or status >= 500
    return False


def inject_fault(operation, event):
    """Simulate an outage of one operation (test scenarios T9 and T10).

    `testFault` only reaches this point when LoadRequest has let it through,
    which requires the FaultInjectionEnabled stack parameter to be "true".
    `retryCount` is the Step Functions context value $$.State.RetryCount, so a
    TRANSIENT fault with failures=2 fails twice and succeeds on the third try.
    """
    fault = event.get("testFault")
    if not fault or fault.get("operation") != operation:
        return
    if fault["type"] == "PERMANENT":
        raise PermanentServiceError("simulated permanent outage")
    if int(event.get("retryCount", 0)) < fault["failures"]:
        raise TransientServiceError("simulated temporary outage")


def operation(name):
    """Decorate a Lambda handler with the behaviour every function shares.

    Every error message starts with "[<operation>]". RecordFailure uses that
    prefix to store which operation failed.
    """

    def decorate(handler):
        @functools.wraps(handler)
        def wrapper(event, context):
            started = time.time()
            trace = {
                "operation": name,
                "registrationId": event.get("registrationId"),
                "courseId": event.get("courseId"),
                "retryCount": event.get("retryCount", 0),
            }
            trace = {k: v for k, v in trace.items() if v is not None}
            try:
                inject_fault(name, event)
                result = handler(event, context)
            except (
                TransientServiceError,
                PermanentServiceError,
                EnrolmentConflictError,
            ) as error:
                log("ERROR", str(error), errorType=type(error).__name__, **trace)
                raise type(error)(f"[{name}] {error}") from error
            except Exception as error:
                kind = TransientServiceError if is_transient(error) else PermanentServiceError
                detail = f"{type(error).__name__}: {error}"
                log("ERROR", detail, errorType=kind.__name__, **trace)
                raise kind(f"[{name}] {detail}") from error
            log("INFO", "completed", durationMs=round((time.time() - started) * 1000), **trace)
            return result

        return wrapper

    return decorate
