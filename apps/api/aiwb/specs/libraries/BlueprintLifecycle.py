# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Blueprint lifecycle assertions and cleanup through the system's external interfaces."""

from typing import Any

from robot.api.deco import keyword
from robot.errors import ExecutionStatus
from robot.libraries.BuiltIn import BuiltIn


class BlueprintLifecycle:
    ROBOT_LIBRARY_SCOPE = "TEST"
    ROBOT_AUTO_KEYWORDS = False

    def __init__(self) -> None:
        self._builtin = BuiltIn()
        self._created: list[tuple[str, str]] = []
        self._blueprint = "agentic-rag"
        self._namespace = ""
        self._deployment = ""
        self._url = ""

    def _run(self, name: str, *args: Any) -> Any:
        return self._builtin.run_keyword(name, *args)

    @keyword("the Agentic RAG blueprint is deployed")
    def deploy(self, platform: str = "instinct") -> None:
        self._namespace = self._run("Get Project Namespace")
        response = self._run("Deploy blueprint", self._namespace, self._blueprint, f"platform={platform}")
        self._deployment = response.json()["id"]
        self._created.append((self._namespace, self._deployment))
        self._url = response.json()["accessUrl"]

    @keyword("the blueprint deployment should be found in the project")
    def should_be_found(self) -> None:
        response = self._run("List blueprint deployments", self._namespace, self._blueprint)
        assert self._deployment in {item["id"] for item in response.json()["data"]}, (
            "Deployment is missing from the project"
        )
        current = self._run("Get blueprint deployment", self._namespace, self._blueprint, self._deployment)
        assert current.json()["id"] == self._deployment, "The returned deployment does not match the requested one"

    @keyword("the blueprint deployment should be ready and accessible")
    def should_be_accessible(self) -> None:
        self._run("Wait Until Keyword Succeeds", "15 min", "10 sec", "Blueprint application should respond")

    @keyword("Blueprint application should respond")
    def application_should_respond(self) -> None:
        current = self._run("Get blueprint deployment", self._namespace, self._blueprint, self._deployment)
        assert current.json()["status"] == "ready", f"Blueprint is not ready: {current.json()}"
        self._run("Get blueprint application", self._url, self._deployment)

    @keyword("the blueprint deployment is deleted")
    def delete(self) -> None:
        self._run("Delete blueprint deployment", self._namespace, self._blueprint, self._deployment)

    @keyword("the blueprint deployment should no longer be found in the project")
    def should_be_absent(self) -> None:
        response = self._run("List blueprint deployments", self._namespace, self._blueprint)
        assert self._deployment not in {item["id"] for item in response.json()["data"]}, (
            "Deleted deployment is still listed"
        )
        self._run("Get blueprint deployment", self._namespace, self._blueprint, self._deployment, "expected_status=404")

    @keyword("the blueprint deployment should leave nothing behind in the project")
    def should_leave_nothing(self) -> None:
        self._wait_for_cleanup(self._namespace, self._deployment)

    def _wait_for_cleanup(self, namespace: str, deployment: str) -> None:
        self._run(
            "Wait Until Keyword Succeeds", "3 min", "5 sec", "Blueprint resources should be gone", namespace, deployment
        )

    @keyword("Blueprint resources should be gone")
    def resources_should_be_gone(self, namespace: str, deployment: str) -> None:
        result = self._run(
            "Run Process",
            "kubectl",
            "get",
            # The kinds a blueprint may create, plus the pods and replica sets its deployments
            # own. `all`, or any kind a project member cannot list, makes the check fail on
            # permissions instead of on leftovers.
            "deployment,replicaset,pod,service,configmap,pvc,httproute",
            "-n",
            namespace,
            "-l",
            # Robot reads an unescaped `name=value` as a named argument, which would end the
            # positional kubectl arguments here and fail the keyword call.
            rf"airm.silogen.ai/blueprint-deployment-id\={deployment}",
            "--no-headers",
            "timeout=20 sec",
            "on_timeout=kill",
        )
        assert result.rc == 0, f"Could not inspect blueprint resources: {result.stderr}"
        assert not result.stdout.strip(), f"Blueprint resources remain: {result.stdout}"

    @keyword("Clean Up Blueprint Deployments")
    def cleanup(self) -> None:
        failures = []
        for namespace, deployment in self._created:
            try:
                response = self._run(
                    "Delete blueprint deployment", namespace, self._blueprint, deployment, "expected_status=any"
                )
                assert response.status_code in (204, 404), f"Deletion returned {response.status_code}: {response.text}"
                self._wait_for_cleanup(namespace, deployment)
            except Exception as error:
                if isinstance(error, ExecutionStatus) and (error.timeout or error.exit):
                    raise
                failures.append(f"{deployment}: {error}")
        if failures:
            raise AssertionError("Blueprint cleanup failed: " + "; ".join(failures))
