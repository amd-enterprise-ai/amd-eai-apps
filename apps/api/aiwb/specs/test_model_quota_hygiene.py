# Copyright © Advanced Micro Devices, Inc., or its affiliates.
#
# SPDX-License-Identifier: MIT

"""Static guards for catalog-sized GPU quota in model-driven scenarios."""

import re
from pathlib import Path

SPECS_DIR = Path(__file__).resolve().parent
UI_SPECS_DIR = SPECS_DIR.parents[2] / "ui" / "aiwb" / "specs"
MODEL_DRIVEN_SOURCES = (
    SPECS_DIR / "adapter_serving.robot",
    SPECS_DIR / "ai_gateway.robot",
    SPECS_DIR / "aims.robot",
    SPECS_DIR / "aims_scaling.robot",
    SPECS_DIR / "custom_models.robot",
    SPECS_DIR / "custom_model_transcription.robot",
    SPECS_DIR / "api_keys.robot",
    SPECS_DIR / "chat.robot",
    SPECS_DIR / "diffusion.robot",
    SPECS_DIR / "finetuning.robot",
    SPECS_DIR / "resources" / "aiwb_ai_gateway.resource",
    SPECS_DIR / "resources" / "aiwb_adapter_serving.resource",
    SPECS_DIR / "resources" / "aiwb_aims.resource",
    SPECS_DIR / "resources" / "aiwb_models.resource",
    SPECS_DIR / "resources" / "aiwb_custom_models.resource",
    SPECS_DIR / "resources" / "aiwb_diffusion.resource",
    SPECS_DIR / "resources" / "aims" / "api_keys.resource",
    UI_SPECS_DIR / "aim_catalog.robot",
    UI_SPECS_DIR / "api_keys.robot",
    UI_SPECS_DIR / "chat.robot",
    UI_SPECS_DIR / "lora_adapters.robot",
    UI_SPECS_DIR / "loras.robot",
    UI_SPECS_DIR / "resources" / "custom_model_deploy.resource",
)
API_KEYS = SPECS_DIR / "api_keys.robot"
FINETUNING = SPECS_DIR / "finetuning.robot"
AIMS = SPECS_DIR / "aims.robot"
AIMS_RESOURCE = SPECS_DIR / "resources" / "aiwb_aims.resource"
ADAPTER_SERVING = SPECS_DIR / "adapter_serving.robot"
AI_GATEWAY = SPECS_DIR / "ai_gateway.robot"
AI_GATEWAY_RESOURCE = SPECS_DIR / "resources" / "aiwb_ai_gateway.resource"
API_KEY_AIMS_RESOURCE = SPECS_DIR / "resources" / "aims" / "api_keys.resource"
MODELS_RESOURCE = SPECS_DIR / "resources" / "aiwb_models.resource"

# A literal count, whether bare (gpu_count=2) or wrapped as a Robot number (gpu_count=${2}).
HARD_CODED_GPU_QUOTA = re.compile(r"gpu_count=\$?\{?\s*\d")


def _declares_variable(text: str, name: str) -> bool:
    """Whether the variables table declares ``name`` with a ${None} default.

    Matches on tokens rather than the table's column alignment, which robotidy and
    manual reformatting are both free to change without altering the declaration.
    """
    return re.search(rf"^{re.escape(name)}[ \t]+\$\{{None\}}[ \t]*$", text, re.MULTILINE) is not None


def _calls(text: str, keyword: str, *arguments: str) -> bool:
    """Whether ``keyword`` is called with ``arguments`` in order, ignoring column widths."""
    pattern = re.escape(keyword) + "".join(rf"[ \t]+{re.escape(argument)}" for argument in arguments)
    return re.search(pattern, text) is not None


def _declares_library(text: str, name: str) -> bool:
    return re.search(rf"^Library[ \t]+{re.escape(name)}[ \t]*$", text, re.MULTILINE) is not None


def _robot_block(text: str, name: str) -> str:
    lines = text.splitlines()
    start = next((index for index, line in enumerate(lines) if line.rstrip() == name), None)
    assert start is not None, f"Robot block {name!r} not found"
    body = []
    for line in lines[start + 1 :]:
        if line and not line[0].isspace():
            break
        body.append(line)
    return "\n".join(body)


def test_model_driven_sources_do_not_hard_code_gpu_quota():
    for source in MODEL_DRIVEN_SOURCES:
        assert not HARD_CODED_GPU_QUOTA.search(source.read_text()), (
            f"{source.name} must size quota to the selected model"
        )


def test_api_key_aim_scenarios_use_selected_model_gpu_quota():
    text = API_KEYS.read_text()

    for scenario in (
        "Access AIMS model without api key",
        "Assign multiple keys to single AIMS model",
    ):
        block = _robot_block(text, scenario)
        assert "the project has GPU quota available" in block
        assert "gpu_count=2" not in block


def test_gpu_quota_keyword_scales_all_selected_aim_resources():
    text = AIMS_RESOURCE.read_text()
    block = _robot_block(text, "The project has GPU quota available")
    helper = _robot_block(text, "Set project quota for model GPU count")

    assert "An AIM exists in system" in block
    assert _calls(block, "Set project quota for model GPU count", "${TEST_AIM_GPU_COUNT}")
    assert "Get Model Resource Quota" in helper
    assert _calls(
        helper,
        "The project is given GPU quota once the cluster can grant it",
        "${gpu_count}",
        "${cpu_milli_cores}",
        "${memory_bytes}",
    )
    assert "gpu_count=2" not in block


def test_planned_output_scenarios_use_selected_recipe_quota():
    text = FINETUNING.read_text()
    expectations = {
        "Running fine-tuning job reports its planned output": "the project has fine-tuning quota available",
        "Adapter fine-tuning job reports its planned output": "the project has adapter fine-tuning quota available",
    }

    for scenario, quota_step in expectations.items():
        block = _robot_block(text, scenario)
        assert quota_step in block
        assert "gpu_count=2" not in block


def test_finetuning_quota_keywords_scale_selected_recipe_resources():
    text = MODELS_RESOURCE.read_text()

    for keyword in (
        "The project has fine-tuning quota available",
        "The project has adapter fine-tuning quota available",
    ):
        block = _robot_block(text, keyword)
        assert "Get Finetuning Resource Quota" in block
        assert "${TEST_FINETUNING_GPU_COUNT}" in block
        assert _calls(
            block,
            "The project is given GPU quota once the cluster can grant it",
            "${gpu_count}",
            "${cpu_milli_cores}",
            "${memory_bytes}",
        )


def test_full_finetuning_caches_one_selection_for_quota_and_submission():
    text = MODELS_RESOURCE.read_text()
    selector = _robot_block(text, "Get smallest finetunable catalog model")
    submit = _robot_block(text, "A finetune request is sent")

    assert _declares_variable(text, "${TEST_FINETUNING_BASE_MODEL}")
    assert _declares_variable(text, "${TEST_ADAPTER_RECIPE_NAME}")
    assert "${TEST_FINETUNING_BASE_MODEL}" in selector
    assert "Get smallest finetunable catalog model" in submit
    assert _calls(submit, "Finetune model", "${base_model_name}")


def test_gateway_selection_precedes_quota_and_carries_override_profile():
    gateway_suite = AI_GATEWAY.read_text()
    gateway_resource = AI_GATEWAY_RESOURCE.read_text()

    assert "the gateway project has GPU quota available" in gateway_suite
    quota = _robot_block(gateway_resource, "The gateway project has GPU quota available")
    selector = _robot_block(gateway_resource, "The smallest deployable AIM is selected")
    assert quota.index("The smallest deployable AIM is selected") < quota.index("Set project quota")
    assert "The pinned AIM override" in selector
    assert "${TEST_AIM_PROFILE_NAME}" in selector
    assert "${TEST_AIM_GPU_COUNT}" in selector


def test_pinned_aim_override_survives_an_unplaceable_catalog_lookup():
    override = _robot_block(AI_GATEWAY_RESOURCE.read_text(), "The pinned AIM override")

    assert "Get Deployable Aim Profile" in override
    # The override exists for clusters whose catalog cannot place the pinned model,
    # so the lookup it now performs must not be able to fail the gateway suite.
    assert "TRY" in override and "EXCEPT" in override
    assert override.index("Get Deployable Aim Profile") < override.index("EXCEPT")
    assert _calls(override, "VAR", "${profile_name}", "${None}")
    assert _calls(override, "VAR", "${gpu_count}", "${OVERRIDE_FALLBACK_GPU_COUNT}")
    # The handler must log a message built beforehand. Robot's "..." continues the cell
    # list, not the string, so a multi-cell message binds its tail to Log's level argument
    # and the handler raises instead of completing the fallback.
    handler = override[override.index("EXCEPT") :]
    assert re.search(r"^\s+Log[ \t]+\$\{\w+\}[ \t]+WARN[ \t]*$", handler, re.MULTILINE)


def test_selected_aim_profile_is_not_re_resolved_after_a_fallback():
    block = _robot_block(AIMS_RESOURCE.read_text(), "An AIM exists in system")

    # A selector that fell back leaves no profile but does set the GPU count, so gating
    # re-resolution on the profile alone would repeat the lookup the fallback absorbed —
    # here without a TRY/EXCEPT to catch it.
    assert "$profile_name is None and $gpu_count is None" in block
    assert block.index("$gpu_count is None") < block.index("Get Deployable Aim Profile")


def test_dual_aim_quota_sums_both_selected_models_before_second_deploy():
    aim_resource = AIMS_RESOURCE.read_text()
    block = _robot_block(API_KEY_AIMS_RESOURCE.read_text(), "A second AIM model is running")

    assert _declares_variable(aim_resource, "${TEST_AIM_PROFILE_NAME}")
    assert _declares_variable(aim_resource, "${TEST_AIM_GPU_COUNT}")
    assert _calls(block, "Evaluate", "int($saved_gpu_count) + int($aim_b_gpu_count)")
    assert block.index("Set project quota for model GPU count") < block.index("AIM is deployed and running")
    assert _calls(block, "VAR", "${TEST_AIM_PROFILE_NAME}", "${aim_b_profile_name}")


def test_runtime_override_and_adapter_flows_size_the_profile_actually_deployed():
    aims = AIMS.read_text()
    adapter = ADAPTER_SERVING.read_text()
    aim_resource = AIMS_RESOURCE.read_text()

    for scenario in (
        "Deploy AIM with runtime profile overrides persists on AIMService CR",
        "Deploy-time profile overrides reach the catalog AIM inference pod",
    ):
        assert "the project has runtime-override quota available" in _robot_block(aims, scenario)
    override_quota = _robot_block(aim_resource, "The project has runtime-override quota available")
    assert override_quota.index("AIM deployments created by this suite are removed") < override_quota.index(
        "Set project quota for model GPU count"
    )
    assert _calls(
        override_quota,
        "Set project quota for model GPU count",
        "${2}",
    )
    for scenario in (
        "A deployment actually serves a compatible adapter",
        "Deploying with adapters left free to change onto hardware that can carry them is accepted",
    ):
        block = _robot_block(adapter, scenario)
        assert "the project has adapter-serving quota available" in block
        assert block.index("adapter-serving quota") < block.index("When ")


def test_every_quota_sizing_keyword_waits_for_the_queue_to_carry_the_quota():
    """AIRM answers a quota change before it reconciles the ClusterQueue, so a deploy submitted
    in that window is judged against the old quota and its predictor stays gated."""
    waiter = "The project's GPU quota is in force in its queue"
    blocks = (
        (AIMS_RESOURCE, "Set project quota for model GPU count"),
        (MODELS_RESOURCE, "The project has fine-tuning quota available"),
        (MODELS_RESOURCE, "The project has adapter fine-tuning quota available"),
    )
    for source, keyword in blocks:
        block = _robot_block(source.read_text(), keyword)
        assert _calls(block, waiter, "${gpu_count}"), f"{keyword} must wait for the queue"
        setter = "project quota is set to" if "project quota is set to" in block else "once the cluster can grant it"
        assert block.index(setter) < block.index(waiter)

    helper = _robot_block(AIMS_RESOURCE.read_text(), waiter)
    assert _calls(helper, "Project GPU quota is in force", "${namespace}", "${gpu_count}")


def test_ui_suites_that_deploy_models_remove_what_they_deployed_before_their_projects_go():
    """A deployment left running keeps its GPU admitted; the per-suite removal releases it, and it
    runs before project cleanup so the project still exists to undeploy from."""
    removal = "AIM deployments created by this suite are removed"
    for name in (
        "aim_versions",
        "workload_connect",
        "deleted_workloads",
        "api_keys",
        "chat",
        "aim_catalog",
        "dashboard",
    ):
        text = (UI_SPECS_DIR / f"{name}.robot").read_text()
        line = next(line for line in text.splitlines() if line.startswith("Suite Teardown"))
        assert removal in line, name
        assert line.index(removal) < line.index("Clean Up All Created Projects"), name


def test_teardowns_that_used_to_fire_and_forget_now_wait_for_the_deployment_to_go():
    custom = (UI_SPECS_DIR / "resources" / "custom_model_deploy.resource").read_text()
    block = _robot_block(custom, "Clean up custom model deployment if present")
    assert "Every AIM deployment is removed" in block
    assert "Undeploy AIM" not in block
    assert "Run Keyword And Ignore Error" not in block

    loras = (UI_SPECS_DIR / "loras.robot").read_text()
    scenario = _robot_block(loras, "Dynamic LoRA deployment shows its profile on the dashboard")
    assert "Remove AIM deployment if present and wait until it is gone" in scenario


def test_catalog_deploy_template_waits_for_the_queue_to_carry_its_quota():
    catalog = (SPECS_DIR / "resources" / "aim_catalog.resource").read_text()
    block = _robot_block(catalog, "Test Template: Deploy AIM Model")
    waiter = "The project's GPU quota is in force in its queue"
    assert _calls(block, waiter, "${MAX_GPU_COUNT}")
    claim = "The project is given GPU quota once the cluster can grant it    ${MAX_GPU_COUNT}"
    assert block.index(claim) < block.index(waiter) < block.index("Deploy AIM")
    # A single unretried request fails for good when it lands while a sibling lane briefly over-claims.
    assert "Project quota is set to" not in block


def test_adapter_serving_teardown_waits_for_the_deployment_to_go():
    adapter = (SPECS_DIR / "resources" / "aiwb_adapter_serving.resource").read_text()
    block = _robot_block(adapter, "Remove the deployment created by this test")
    assert "Remove AIM deployment if present and wait until it is gone" in block


def test_custom_model_cleanup_removes_every_deployment_of_its_model_through_the_shared_removal():
    custom = (UI_SPECS_DIR / "resources" / "custom_model_deploy.resource").read_text()
    block = _robot_block(custom, "Clean up custom model deployment if present")
    assert _calls(block, "AIM deployments serving model", "${services}", "${model_name}", "${ns}")
    assert _calls(block, "Every AIM deployment is removed", "${deployments}")
    assert "TRY" not in block


def test_removal_keywords_come_from_the_python_library_not_the_resource():
    """The removal decisions are unit tested in test_aim_deployment_removal.py; a same-named
    resource keyword would silently take precedence over the library's."""
    aims = AIMS_RESOURCE.read_text()
    assert _declares_library(aims, "AIMDeploymentRemoval")
    for name in (
        "Recorded AIM deployment is removed",
        "Remove AIM deployment if present and wait until it is gone",
        "Every AIM deployment is removed",
    ):
        assert not any(line.rstrip() == name for line in aims.splitlines()), name
    suite_removal = _robot_block(aims, "AIM deployments created by this suite are removed")
    assert _calls(suite_removal, "Every AIM deployment is removed", "${created}")
    assert "TRY" not in suite_removal
