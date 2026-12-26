import copy
import json

import pytest
from conftest import ROOT, load_function

load_request = load_function("load_request")
VALID = json.loads((ROOT / "samples" / "T01-valid.json").read_text())


def test_sample_request_is_valid():
    assert load_request.validate(VALID, "2026-FALL") == []


@pytest.mark.parametrize(
    "change",
    [
        {"registrationId": None},
        {"registrationId": "a b"},
        {"registrationId": "REG-1001\n"},
        {"studentId": 101},
        {"semester": "FALL-2026"},
        {"semester": "2025-FALL"},
        {"courses": []},
        {"courses": "SE4458"},
        {"courses": ["SE4458"]},
        {"courses": [{"courseId": "SE4458"}]},
        {"courses": VALID["courses"] * 4},
    ],
)
def test_invalid_requests(change):
    assert load_request.validate({**VALID, **change}, "2026-FALL")


@pytest.mark.parametrize("body", [b"", b"{", b"[]", b"\xff\xfe", b" " * 70000])
def test_unreadable_files(body):
    document, errors = load_request.parse(body)
    assert document is None and errors


def test_hash_ignores_formatting_and_test_fault():
    other = {**dict(reversed(list(copy.deepcopy(VALID).items()))), "testFault": {"type": "PERMANENT"}}
    assert load_request.payload_hash(VALID, b"a") == load_request.payload_hash(other, b"b")
    assert load_request.payload_hash(VALID, b"") != load_request.payload_hash({**VALID, "studentId": "X"}, b"")


def test_faults_are_ignored_unless_enabled(monkeypatch):
    document = {"testFault": {"operation": "CheckTuition", "type": "TRANSIENT", "failures": 2}}
    monkeypatch.delenv("FAULT_INJECTION_ENABLED", raising=False)
    assert load_request.read_test_fault(document) is None
    monkeypatch.setenv("FAULT_INJECTION_ENABLED", "true")
    assert load_request.read_test_fault(document) == document["testFault"]
