# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Decision logic for confirming that deleted projects are really gone.

Each wait runs under one atomic ``Run Keyword And Return Status``: Robot's teardown
continue-on-failure executes statements after a failing call, so a flag set by a follow-up
statement could record a deletion that never completed.
"""

import subprocess
import time
from collections.abc import Callable

from robot.api.deco import keyword
from robot.libraries.BuiltIn import BuiltIn

READ_TIMEOUT_SECONDS = 10.0


def read_resource_leftover(
    label: str,
    kubectl_args: list[str],
    time_left: Callable[[], float],
    *,
    read_timeout: float = READ_TIMEOUT_SECONDS,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> str | None:
    """Return ``label`` if the kubectl read lists anything, a not-verified note if it cannot be read, else None.

    The read is killed after min(read_timeout, time left in the settle budget), so a stalled kubectl
    cannot hold the wait past its deadline; an unreadable resource is never reported as absent.
    """
    budget = min(read_timeout, time_left())
    if budget <= 0:
        return f"{label} (not verified: settle budget exhausted)"
    command = ["kubectl", *kubectl_args, "-o", "name", f"--request-timeout={max(1, int(budget * 1000))}ms"]
    try:
        result = runner(command, capture_output=True, text=True, timeout=budget)
    except subprocess.TimeoutExpired:
        return f"{label} (not verified: kubectl read timed out after {budget:g}s)"
    except OSError as error:
        return f"{label} (not verified: {error})"
    if result.returncode != 0:
        return f"{label} (not verified: kubectl exit {result.returncode}: {result.stderr.strip()})"
    return label if result.stdout.strip() else None


def project_leftover_after_read(
    run_keyword: Callable[..., object], project_id: str, budget: float, delete_status: str | None = None
) -> str | None:
    """Return a leftover note unless the project reads as deleted within ``budget`` seconds.

    A Robot keyword timeout is raised, not returned, and ``Run Keyword And Return Status`` lets it
    through and aborts the whole wait, so it is caught here and reported as not verified.
    """
    try:
        run_keyword(
            "Project Should Be Gone Within Read Budget", project_id, f"{max(1, int(budget * 1000))} milliseconds"
        )
    except Exception as error:
        text = str(error).splitlines()[0] if str(error) else type(error).__name__
        # The DELETE status is what tells a deletion the API accepted but never finished from a refused one.
        prefix = f"DELETE {delete_status}; " if delete_status else ""
        return f"project {project_id} ({prefix}not verified: {text})"
    return None


def _unsettled_message(elapsed: float, settle_seconds: float, leftovers: list[str]) -> str:
    detail = (
        f"resources still exist: {', '.join(leftovers)}"
        if leftovers
        else "resources did not remain absent for the full settle window"
    )
    return f"Deleted project cleanup did not settle after {elapsed:.0f}s of waiting (settle window {settle_seconds:g}s): {detail}"


def assert_resources_settle_absent(
    find_leftovers: Callable[[Callable[[], float]], list[str]],
    settle_seconds: float,
    timeout_seconds: float,
    poll_seconds: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Return once ``find_leftovers`` has reported nothing for ``settle_seconds``; fail if something exists at the deadline.

    ``find_leftovers`` receives a callable giving the seconds left before the deadline so each read
    can be bounded by it. The wait is bounded by ``timeout_seconds`` and never sleeps past it. A single clean reading is not
    enough because the queue operator can re-create a ClusterQueue after its namespace is gone.
    """
    start = clock()
    deadline = start + timeout_seconds
    clean_since: float | None = None
    leftovers: list[str] = []
    polled = False
    while True:
        now = clock()
        if polled and now >= deadline:
            # Fail on the last completed poll: another one would only report an exhausted budget.
            raise AssertionError(_unsettled_message(now - start, settle_seconds, leftovers))
        leftovers = find_leftovers(lambda: deadline - clock())
        polled = True
        now = clock()
        if now > deadline:
            # A poll that finishes past the budget verifies nothing, even when it read clean.
            late = f"not verified: the last poll finished {now - deadline:.0f}s past the {timeout_seconds:g}s budget"
            raise AssertionError(_unsettled_message(now - start, settle_seconds, [*leftovers, late]))
        if not leftovers:
            clean_since = now if clean_since is None else clean_since
            if now - clean_since >= settle_seconds:
                return
        else:
            clean_since = None
        sleep(min(poll_seconds, max(0.0, deadline - now)))


# Module-level so it is shared by every suite in the run: the run-root teardown settles projects that
# child suites created or adopted, and cannot see their Robot variables.
_PROJECT_NAMES_BY_ID: dict[str, str] = {}
# The status each project's DELETE last got, so a cleanup failure can say whether the API accepted the deletion.
_DELETE_STATUS_BY_ID: dict[str, str] = {}


@keyword("Forget Project Delete Status")
def forget_project_delete_status(project_id: str) -> None:
    """Drop the recorded DELETE status before a new attempt, so a failed attempt cannot inherit an earlier success."""
    _DELETE_STATUS_BY_ID.pop(project_id, None)


@keyword("Record Project Delete Status")
def record_project_delete_status(project_id: str, status_code: object) -> None:
    """Record the status a cleanup's DELETE of this project got; a failure report names it."""
    _DELETE_STATUS_BY_ID[project_id] = str(status_code)


@keyword("Remember Project Name")
def remember_project_name(project_id: str, project_name: str) -> None:
    """Record a created or adopted project's name (its namespace and ClusterQueue share it) for settlement."""
    _PROJECT_NAMES_BY_ID[project_id] = project_name


@keyword("Settle Registered Project Deletion")
def settle_registered_project_deletion(
    project_ids: list,
    settle_seconds: float = 30,
    timeout_seconds: float = 120,
    poll_seconds: float = 2,
) -> None:
    """Settle the deleted projects by their remembered names, failing on any leftover or unregistered project.

    A tracked project whose name was never remembered cannot have its namespace or queues checked, so it
    is reported as not verified instead of being treated as settled.
    """
    names = {
        project_id: _PROJECT_NAMES_BY_ID[project_id] for project_id in project_ids if project_id in _PROJECT_NAMES_BY_ID
    }
    unregistered = [project_id for project_id in project_ids if project_id not in _PROJECT_NAMES_BY_ID]
    problems = []
    if names:
        try:
            wait_for_project_cleanup_settlement(names, settle_seconds, timeout_seconds, poll_seconds)
        except AssertionError as error:
            problems.append(str(error))
    if unregistered:
        problems.append(
            f"not verified: no name was registered for tracked project(s) {unregistered}, "
            "so their namespace and queues were not checked"
        )
    if problems:
        raise AssertionError(" | ".join(problems))


@keyword("Wait For Project Cleanup Settlement")
def wait_for_project_cleanup_settlement(
    project_names_by_id: dict,
    settle_seconds: float = 30,
    timeout_seconds: float = 120,
    poll_seconds: float = 2,
) -> None:
    """Fail naming any project, namespace or ClusterQueue that exists when the bounded settle wait ends.

    Namespace and ClusterQueue share the project's name. The wait is shared by all projects.
    """
    builtin = BuiltIn()

    def find_leftovers(time_left: Callable[[], float]) -> list[str]:
        leftovers = []
        for project_id, name in project_names_by_id.items():
            budget = min(READ_TIMEOUT_SECONDS, time_left())
            if budget <= 0:
                leftovers.append(
                    f"project {project_id} (DELETE {_DELETE_STATUS_BY_ID.get(project_id, 'unknown')}; not verified: settle budget exhausted)"
                )
            else:
                project_leftover = project_leftover_after_read(
                    builtin.run_keyword, project_id, budget, _DELETE_STATUS_BY_ID.get(project_id, "unknown")
                )
                if project_leftover:
                    leftovers.append(project_leftover)
            for label, args in (
                (f"namespace {name}", ["get", "namespace", name, "--ignore-not-found"]),
                (f"LocalQueue in namespace {name}", ["get", "localqueues.kueue.x-k8s.io", "-n", name]),
                (
                    f"ClusterQueue {name}",
                    ["get", "clusterqueues.kueue.x-k8s.io", f"--field-selector=metadata.name={name}"],
                ),
            ):
                leftover = read_resource_leftover(label, args, time_left)
                if leftover:
                    leftovers.append(leftover)
        return leftovers

    assert_resources_settle_absent(find_leftovers, float(settle_seconds), float(timeout_seconds), float(poll_seconds))
    builtin.log(f"Project cleanup settled for {sorted(project_names_by_id.values())}", "INFO")


@keyword("Projects Should Be Confirmed Deleted")
def projects_should_be_confirmed_deleted(project_ids: list, wait_keyword: str, timeout: str = "1 min") -> None:
    """Waits for every project with ``wait_keyword``, then fails naming the ones whose deletion was not confirmed.

    Every project is attempted before the failure, so one stuck deletion cannot hide the rest, and
    success is only reported when nothing is left behind for the next suite to inherit. The failure
    names, per project, the status its DELETE got and the wait's last error.
    """
    builtin = BuiltIn()
    unconfirmed = []
    causes = []
    for project_id in project_ids:
        status, message = builtin.run_keyword("Run Keyword And Ignore Error", wait_keyword, project_id, timeout)
        if status == "PASS":
            builtin.log(f"Project {project_id} deletion confirmed", "DEBUG")
        else:
            builtin.log(f"Project {project_id} deletion verification failed", "WARN")
            unconfirmed.append(project_id)
            causes.append(unconfirmed_deletion_cause(project_id, message))

    if unconfirmed:
        raise AssertionError(unconfirmed_deletion_failure(unconfirmed, causes))


@keyword("Unconfirmed Deletion Cause")
def unconfirmed_deletion_cause(project_id: str, message: object) -> str:
    """What the project's DELETE got and why the wait gave up, on one line.

    Together they tell a deletion the API accepted but never finished apart from a refused one or a failed
    read, which is what lets a failure report be recognised as the known slow-deletion race.
    """
    text = str(message)
    delete_status = _DELETE_STATUS_BY_ID.get(project_id, "unknown")
    return f"{project_id}: DELETE {delete_status}; {text.splitlines()[0] if text else 'no error text'}"


def unconfirmed_deletion_failure(project_ids: list, causes: list) -> str:
    """The one failure text every project cleanup raises for deletions it could not confirm."""
    return f"Project deletion was not confirmed for: {list(project_ids)}. Causes: {'; '.join(causes)}"


@keyword("Cluster Queue Should Be Absent Now")
def cluster_queue_should_be_absent_now(
    queue: str,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    time_left: Callable[[], float] = lambda: READ_TIMEOUT_SECONDS,
) -> None:
    """Fails unless a bounded, successful read finds no ClusterQueue of that name; an unreadable cluster is never absence."""
    leftover = read_resource_leftover(
        f"ClusterQueue {queue}",
        ["get", "clusterqueues.kueue.x-k8s.io", f"--field-selector=metadata.name={queue}"],
        time_left,
        runner=runner,
    )
    if leftover:
        raise AssertionError(f"{leftover} still exists or cannot be read")


@keyword("Queue Configuration Should Be Ready Now")
def queue_configuration_should_be_ready_now(
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    time_left: Callable[[], float] = lambda: READ_TIMEOUT_SECONDS,
) -> None:
    """Fails unless a bounded read shows the Kaiwo queue configuration READY; a leftover queue turns it FAILED.

    Strict on purpose, unlike the lenient suite-start check in QueueConfigPreflight (which lets an unreadable cluster
    pass): after a deletion, an unreadable or not-READY configuration is no proof that the queue is usable.
    """
    budget = min(READ_TIMEOUT_SECONDS, time_left())
    if budget <= 0:
        raise AssertionError("Cannot read the queue configuration: settle budget exhausted")
    command = [
        "kubectl",
        "get",
        "kaiwoqueueconfigs.kaiwo.silogen.ai",
        "kaiwo",
        "-o",
        "jsonpath={.status.status}",
        f"--request-timeout={max(1, int(budget * 1000))}ms",
    ]
    try:
        result = (runner or subprocess.run)(command, capture_output=True, text=True, timeout=budget)
    except (subprocess.TimeoutExpired, OSError) as error:
        raise AssertionError(f"Cannot read the queue configuration: {error}") from error
    if result.returncode != 0:
        raise AssertionError(f"Cannot read the queue configuration: {result.stderr.strip()}")
    if result.stdout.strip() != "READY":
        raise AssertionError(f"Queue configuration is {result.stdout.strip() or 'empty'}, not READY")


def _settle(
    check: Callable[[Callable[[], float]], None],
    settle_seconds: float,
    timeout_seconds: float,
    poll_seconds: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> None:
    def find_leftovers(time_left: Callable[[], float]) -> list[str]:
        try:
            check(time_left)
        except AssertionError as error:
            return [str(error)]
        return []

    assert_resources_settle_absent(
        find_leftovers, float(settle_seconds), float(timeout_seconds), float(poll_seconds), clock=clock, sleep=sleep
    )


@keyword("Cluster Queue Should Settle Absent")
def cluster_queue_should_settle_absent(
    queue: str,
    settle_seconds: float = 30,
    timeout_seconds: float = 120,
    poll_seconds: float = 2,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> None:
    """Fails unless the ClusterQueue stays absent for the settle window: the queue operator can re-create it after one clean read."""
    _settle(
        lambda time_left: cluster_queue_should_be_absent_now(queue, runner, time_left),
        settle_seconds,
        timeout_seconds,
        poll_seconds,
        clock,
        sleep,
    )


@keyword("Queue Configuration Should Settle Ready")
def queue_configuration_should_settle_ready(
    settle_seconds: float = 30,
    timeout_seconds: float = 120,
    poll_seconds: float = 2,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> None:
    """Fails unless the Kaiwo queue configuration stays READY for the settle window."""
    _settle(
        lambda time_left: queue_configuration_should_be_ready_now(runner, time_left),
        settle_seconds,
        timeout_seconds,
        poll_seconds,
        clock,
        sleep,
    )


def confirm_deletions_within_budget(
    project_ids: list,
    budget_seconds: float,
    check: Callable[[str, float | None], tuple[bool, str]],
    clock: Callable[[], float] = time.monotonic,
) -> tuple[list, list]:
    """Confirm each project's deletion against ONE deadline shared by all of them, returning (confirmed, causes).

    A fresh window per project would let N blocked deletions cost N x the budget, long enough to hit the run's
    own wall-clock bound before the later ids were attempted at all. ``check(project_id, timeout)`` polls until
    the project is gone for ``timeout`` seconds, or reads it once when ``timeout`` is None: an id reached after
    the budget is spent still gets that one read, without a poll's retry pause, so its cause says what the
    project was doing rather than only that nobody looked. Every id is attempted whatever happened to the
    ones before it.
    """
    deadline = clock() + float(budget_seconds)
    confirmed, causes = [], []
    for project_id in project_ids:
        budget_left = deadline - clock()
        gone, error = check(project_id, budget_left if budget_left > 0 else None)
        if gone:
            confirmed.append(project_id)
        else:
            causes.append(unconfirmed_deletion_cause(project_id, error))
    return confirmed, causes


@keyword("Confirm Project Deletions Within Budget")
def confirm_project_deletions_within_budget(project_ids: list, budget_seconds: float) -> dict:
    """Robot entry point: confirms the deletions with the AIRM wait and read keywords; returns confirmed ids and causes.

    Each check runs under ``Run Keyword And Ignore Error``, so a failed check is a returned status rather than a
    teardown failure that Robot's continue-on-failure would let later statements run past.
    """
    builtin = BuiltIn()

    def check(project_id: str, timeout: float | None) -> tuple[bool, str]:
        if timeout is None:
            status, message = builtin.run_keyword(
                "Run Keyword And Ignore Error", "Resource Should Not Exist", "Get project", project_id
            )
        else:
            status, message = builtin.run_keyword(
                "Run Keyword And Ignore Error", "Wait Until Project Deleted", project_id, f"timeout={timeout}"
            )
        if status != "PASS":
            builtin.log(f"Deletion of adopted project {project_id} not confirmed", "WARN")
        return status == "PASS", str(message)

    confirmed, causes = confirm_deletions_within_budget(project_ids, budget_seconds, check)
    return {"confirmed": confirmed, "causes": causes}
