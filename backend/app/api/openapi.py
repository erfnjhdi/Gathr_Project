from fastapi import FastAPI

PROBLEM_JSON = "application/problem+json"

TAGS = [
    {"name": "auth", "description": "Signup and token issuance."},
    {"name": "workshops", "description": "Workshops, rosters, and enrolling."},
    {
        "name": "enrolments",
        "description": "A student's own enrolments, confirmation, cancellation.",
    },
    {
        "name": "billing",
        "description": "Instructor subscriptions. Recorded by an admin, no payment is processed.",
    },
    {"name": "admin", "description": "Operational endpoints (admin only)."},
]


def _use_problem_media_type(schema: dict) -> None:
    """FastAPI documents error models as application/json. Errors are application/problem+json."""
    for path_item in schema.get("paths", {}).values():
        for operation in path_item.values():
            for status, response in operation.get("responses", {}).items():
                if status.startswith("2"):
                    continue
                content = response.get("content", {})
                if "application/json" in content:
                    content[PROBLEM_JSON] = content.pop("application/json")


def install_openapi(api: FastAPI) -> None:
    original = api.openapi

    def build() -> dict:
        schema = original()
        _use_problem_media_type(schema)
        return schema

    api.openapi = build
