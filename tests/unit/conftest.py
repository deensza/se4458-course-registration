import importlib.util
import pathlib
import sys

import boto3
import pytest
import yaml
from moto import mock_aws

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src" / "common"), str(ROOT / "database")]


class CfnLoader(yaml.SafeLoader):
    """Reads CloudFormation YAML; short intrinsics become {"!Tag": value}."""


def _intrinsic(loader, suffix, node):
    build = {yaml.ScalarNode: loader.construct_scalar, yaml.SequenceNode: loader.construct_sequence}
    return {f"!{suffix}": build.get(type(node), loader.construct_mapping)(node)}


CfnLoader.add_multi_constructor("!", _intrinsic)
TEMPLATE = yaml.load((ROOT / "infrastructure" / "template.yaml").read_text(), CfnLoader)


def load_function(name):
    spec = importlib.util.spec_from_file_location(f"fn_{name}", ROOT / "src" / "functions" / name / "app.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def aws(monkeypatch):
    """In-memory tables created from the real template and filled with the seed data."""
    for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(key, "test")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-central-1")
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.setenv("OPEN_SEMESTER", "2026-FALL")
    with mock_aws():
        from regcommon import data
        import seed

        data._clients.clear()
        db = boto3.resource("dynamodb")
        variables = TEMPLATE["Globals"]["Function"]["Environment"]["Variables"]
        for variable, reference in variables.items():
            if variable.endswith("_TABLE"):
                resource = reference["!Ref"]
                db.create_table(TableName=resource, **TEMPLATE["Resources"][resource]["Properties"])
                monkeypatch.setenv(variable, resource)
        derived = seed.derived_items()
        for name, source in seed.TABLES.items():
            for item in seed.load(source) if source else derived.get(name, []):
                db.Table(f"{name}Table").put_item(Item=item)
        yield db
        data._clients.clear()
