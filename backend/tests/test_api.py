import inspect
import typing
from unittest.mock import Mock
from uuid import uuid4

import azure.functions as func
import pytest
from azure.functions.queue import QueueMessageOutConverter

import function_app
from wavealert.auth import Actor
from wavealert.errors import ApiError
from wavealert.models import Assignment, DeviceCreate
from wavealert.nws import parse_alerts


@pytest.fixture(scope="module")
def indexed_functions():
    return function_app.app.get_functions()


def test_deployed_binding_names_match_python_parameters(indexed_functions):
    for function in indexed_functions:
        parameters = inspect.signature(function.get_user_function()).parameters
        for binding in function.get_dict_repr()["bindings"]:
            if binding["name"] != "$return":
                assert binding["name"] in parameters, function.get_function_name()


def test_scheduled_messages_use_supported_azure_output_type(indexed_functions):
    function = next(f for f in indexed_functions if f.get_function_name() == "schedule_nws")
    parameters = inspect.signature(function.get_user_function()).parameters
    annotation = typing.get_args(parameters["jobs"].annotation)[0]
    assert QueueMessageOutConverter.check_output_type_annotation(annotation)


def test_unauthenticated_portal_request_rejected():
    request = func.HttpRequest(
        "GET", "https://example/api/v1/devices", route_params={"path": "devices"}, body=b""
    )
    response = function_app.portal_api(request)
    assert response.status_code == 401


def test_invalid_json_and_large_payload_are_explicit_errors():
    with pytest.raises(ApiError) as caught:
        function_app.request_body(func.HttpRequest("POST", "https://example", body=b"[" * 33000))
    assert caught.value.status == 413
    with pytest.raises(ApiError) as caught:
        function_app.request_body(func.HttpRequest("POST", "https://example", body=b"[]"))
    assert caught.value.code == "INVALID_JSON"


def test_operator_cannot_grant_access():
    with pytest.raises(ApiError) as caught:
        Actor(str(uuid4()), str(uuid4()), "Operator").require_admin()
    assert caught.value.status == 403


def test_unexpected_error_is_not_success_shaped(caplog):
    callback = Mock(side_effect=RuntimeError("dependency failed"))
    response = function_app.boundary(callback)
    assert response.status_code == 500
    assert "Backend request failed" in caplog.text


def test_registration_rejects_invalid_mac():
    with pytest.raises(ValueError):
        DeviceCreate.model_validate({"factoryMac": "random"})


def test_assignment_requires_concurrency_version():
    with pytest.raises(ValueError):
        Assignment.model_validate({"siteId": str(uuid4())})


def test_empty_nws_collection_is_observation_not_green():
    assert parse_alerts({"type": "FeatureCollection", "features": []}) == []


@pytest.mark.parametrize(
    "document",
    [
        {},
        [],
        {"type": "FeatureCollection", "features": ["invalid"]},
        {"type": "FeatureCollection", "features": [{"properties": {}}]},
        {
            "type": "FeatureCollection",
            "features": [
                {
                    "properties": {
                        "event": "High Surf Warning",
                        "sent": "2026-12-13T10:00:00",
                        "expires": "2026-12-13T12:00:00Z",
                    }
                }
            ],
        },
    ],
)
def test_rejects_malformed_or_ambiguous_nws(document):
    with pytest.raises(ValueError):
        parse_alerts(document)
