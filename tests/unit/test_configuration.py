"""Keeps the workflow definitions, the template and the documented JSON in step."""
import json
import re

import pytest
from conftest import ROOT, TEMPLATE

RESOURCES = TEMPLATE["Resources"]


def states(machine):
    for name, state in machine["States"].items():
        yield name, state, machine
        for child in state.get("Branches", []) + [state[k] for k in ("ItemProcessor",) if k in state]:
            yield from states(child)


@pytest.mark.parametrize("name,resource", [("registration", "RegistrationWorkflow"), ("reporting", "ReportingWorkflow")])
def test_state_machine(name, resource):
    text = (ROOT / "statemachines" / f"{name}.asl.json").read_text()
    machine = json.loads(text)
    used = set(re.findall(r"\$\{(\w+)\}", text))
    assert used == set(RESOURCES[resource]["Properties"]["DefinitionSubstitutions"])
    for state_name, state, scope in states(machine):
        targets = [state.get("Next"), state.get("Default")] + [c["Next"] for c in state.get("Choices", []) + state.get("Catch", [])]
        assert all(t in scope["States"] for t in targets if t), state_name
        if state["Type"] == "Task":
            assert state["Retry"], state_name


def test_registration_workflow_has_every_required_state_type():
    machine = json.loads((ROOT / "statemachines" / "registration.asl.json").read_text())
    types = {state["Type"] for _, state, _ in states(machine)}
    assert {"Task", "Choice", "Parallel", "Map", "Succeed", "Fail"} <= types


def test_documented_rule_matches_template():
    documented = json.loads((ROOT / "infrastructure/eventbridge/registration-upload-rule.json").read_text())
    pattern = RESOURCES["RegistrationUploadRule"]["Properties"]["EventPattern"]
    documented["EventPattern"]["detail"]["bucket"]["name"] = [{"!Ref": "RegistrationsBucket"}]
    assert documented["EventPattern"] == pattern


def test_documented_schedule_matches_template():
    documented = json.loads((ROOT / "infrastructure/eventbridge/report-schedule.json").read_text())
    properties = RESOURCES["ReportSchedulerSchedule"]["Properties"]
    template_input = properties["Target"]["Input"]["!Sub"]
    template_input = template_input.replace("${OpenSemester}", "2026-FALL").replace("${ReportLookbackMinutes}", "0")
    assert json.loads(documented["Target"]["Input"]) == json.loads(template_input)
    assert documented["Target"]["RetryPolicy"] == properties["Target"]["RetryPolicy"]
    assert documented["ScheduleExpression"] == TEMPLATE["Parameters"]["ReportSchedule"]["Default"]
