from pico.capabilities import (
    Capability,
    CapabilityGrant,
    build_capability_requests,
)


def test_process_tool_expands_into_execute_network_and_install_capabilities():
    requests = build_capability_requests(
        request_id="req_1",
        tool_name="run_process",
        args={"argv": ["python", "-m", "pip", "install", "demo"], "network": True},
        paths=(".",),
        environment="docker",
        subject="agent",
    )

    assert [request.capability for request in requests] == [
        Capability.PROCESS_EXECUTE,
        Capability.NETWORK_ACCESS,
        Capability.DEPENDENCY_INSTALL,
    ]
    assert requests[0].executable == "python"
    assert requests[0].argv == ("python", "-m", "pip", "install", "demo")
    assert requests[0].fingerprint == requests[0].fingerprint


def test_capability_grant_is_bound_to_exact_request_fingerprint():
    request = build_capability_requests(
        request_id="req_2",
        tool_name="write_file",
        args={"path": "src/app.py"},
        paths=("src/app.py",),
        environment="docker",
        subject="agent",
    )[0]

    grant = CapabilityGrant.for_request(request, approved_by="policy")

    assert grant.scope == "call"
    assert grant.request_fingerprint == request.fingerprint
    assert grant.capability == Capability.WORKSPACE_WRITE
