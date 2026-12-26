#!/usr/bin/env python3
"""Load the fictional sample data into the deployed DynamoDB tables.

    python database/seed.py --stack se4458-registration --reset

--reset first empties all tables of the stack, so that the test scenarios
always start from the same state.
"""
import argparse
import json
import pathlib

import boto3

SEED = pathlib.Path(__file__).parent / "seed"
# CloudFormation output prefix -> seed file (None: starts empty)
TABLES = {
    "Students": "students",
    "Courses": "courses",
    "Prerequisites": "prerequisites",
    "AcademicHistory": "academic_history",
    "Sections": None,
    "Enrolments": None,
    "TermLoads": None,
    "Requests": None,
    "Items": None,
    "Notifications": None,
}


def load(name):
    return json.loads((SEED / f"{name}.json").read_text())


def derived_items():
    """Enrolments plus the counters that follow from them, so they always agree."""
    credits = {c["courseId"]: c["credits"] for c in load("courses")}
    sections = {(s["courseId"], s["semesterSection"]): {**s, "enrolledCount": 0} for s in load("sections")}
    enrolments, loads = [], {}
    for e in load("enrolments"):
        section = sections[(e["courseId"], f"{e['semester']}#{e['sectionId']}")]
        section["enrolledCount"] += 1
        enrolments.append(
            {
                **e,
                "semesterCourse": f"{e['semester']}#{e['courseId']}",
                "credits": credits[e["courseId"]],
                "timetable": section["timetable"],
            }
        )
        term = loads.setdefault(
            (e["studentId"], e["semester"]),
            {"studentId": e["studentId"], "semester": e["semester"], "registeredCredits": 0, "version": 0},
        )
        term["registeredCredits"] += credits[e["courseId"]]
        term["version"] += 1
    return {"Sections": list(sections.values()), "Enrolments": enrolments, "TermLoads": list(loads.values())}


def empty(table):
    keys = [k["AttributeName"] for k in table.key_schema]
    names = {f"#k{i}": k for i, k in enumerate(keys)}
    args = {"ProjectionExpression": ", ".join(names), "ExpressionAttributeNames": names}
    with table.batch_writer() as batch:
        while True:
            page = table.scan(**args)
            for item in page["Items"]:
                batch.delete_item(Key=item)
            if "LastEvaluatedKey" not in page:
                return
            args["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def stack_outputs(stack, session=boto3):
    described = session.client("cloudformation").describe_stacks(StackName=stack)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in described["Outputs"]}


def seed(stack, reset):
    outputs, dynamodb, derived = stack_outputs(stack), boto3.resource("dynamodb"), derived_items()
    for name, source in TABLES.items():
        table = dynamodb.Table(outputs[f"{name}TableName"])
        if reset:
            empty(table)
        items = load(source) if source else derived.get(name, [])
        with table.batch_writer() as batch:
            for item in items:
                batch.put_item(Item=item)
        print(f"{name:16} {len(items):3} items")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stack", default="se4458-registration")
    parser.add_argument("--reset", action="store_true", help="delete existing data first")
    options = parser.parse_args()
    seed(options.stack, options.reset)
