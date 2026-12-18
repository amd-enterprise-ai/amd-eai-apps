<!--
Copyright © Advanced Micro Devices, Inc., or its affiliates.

SPDX-License-Identifier: MIT
-->

# Workloads Manager

## TL;DR

Set your token into `TOKEN` environment variable and just run register - it will do everything:

```bash
cd apps/api/workloads_manager
uv run wm register
```

This will fetch the pinned workload charts, apply patches, and register the workload to AIRM API at localhost:8001.
To register to a different API endpoint, use the `--url` option:

```bash
uv run wm register --url http://your-api-server:8003
```

## Overview

A package for managing and registering AI workloads using `uv`.

### Setup

1. Make sure you have a `TOKEN` environment variable set for API access:

   ```bash
   export TOKEN=your_token_here
   ```

2. Or copy the template and edit it:

   ```bash
   cp apps/api/workloads_manager/.env.example apps/api/workloads_manager/.env
   # Edit the .env file with your credentials
   ```

The workload charts are pulled from the public
`oci://registry-1.docker.io/amdenterpriseai/<chart name>` repositories.

## Available Commands

All commands should be run from the `apps/api/workloads_manager` directory:

```bash
# Register a workload template (will fetch the charts if needed)
uv run wm register

# Register a specific workload template
uv run wm register aiworkload-llm-finetune-silogen-engine

# Register with auto-yes to all prompts
uv run wm register aiworkload-llm-finetune-silogen-engine --yes

# Register to a specific API endpoint
uv run wm register --url http://your-api-server:8001

# Fetch the pinned charts and apply patches (discards local edits to the charts)
uv run wm init

# Fetch the pinned charts without applying patches
uv run wm init --skip-patches

# Move each chart to its newest release and reapply patches
uv run wm update

# Create patches from your changes
uv run wm create-patches

# Check status of workloads, chart versions and patches
uv run wm status
```

### Chart versions

Each workload chart is versioned on its own and pinned to an exact version in
`workloads_manager/CHART_VERSIONS.yaml`, keyed by the name the chart is published under:

```yaml
aiworkload-dev-workspace-vscode: 1.0.0
```

`wm init` pulls exactly these versions from the registry and unpacks them into
`workloads_manager/data/ai-workloads/workloads/<workload>/helm/`, committed to a local `main`
branch that patches are created against. A pin that is missing, unparseable or not
published fails the command; there is no fallback to another version.

`wm update` moves each pin to the newest release in the same major version and rewrites
the file:

- Pre-releases (`-dev.N`) are never selected. Upstream publishes one for every pull request,
  including ones that are never merged. To try one, pin it by hand.
- A newer major version is reported but not applied, because upstream bumps the major
  version for changes that break consumers. Review it and pin it by hand.
- A chart with no release published yet keeps its pin.

`wm status` shows each pinned version next to the version in the tree and the upstream
source revision it was built from.

### Patch failures

`wm init` exits non-zero if any patch fails to apply. A failed patch can leave conflict
markers in the chart files, so the tree it leaves behind is not safe to package or
register — fix the patches and re-run rather than continuing. `wm update` is the
exception: conflicts are the expected result of moving to a newer upstream version, so it
reports them and leaves the tree for you to resolve by hand.

Conflict markers need the chart version a patch was created against. `wm update` keeps the
previous version in the local tree's history, so a patch made with `wm create-patches`
merges with markers to resolve. A patch whose original version is not in that history,
such as one written before the charts came from the registry, fails without touching
the files: reapply its change by hand and run `wm create-patches`.

To check a patched checkout independently — for conflict markers and unparseable chart
YAML — run `tooling/validate_patched_workloads.py`, which is what CI does before the
image is built:

```bash
uv run python ../../../tooling/validate_patched_workloads.py
```

## Creating Custom Patches

To create your own patches for workloads:

1. Fetch the pinned charts without applying patches:

   ```bash
   uv run wm init --skip-patches
   ```

2. Make your changes to the workload files manually

3. Create patches from your changes:

   ```bash
   uv run wm create-patches
   ```

4. Add the new patch files to git and commit them:

   ```bash
   git add workloads_manager/data/patches/*.patch
   git commit -m "Add new patches for workloads"
   ```

5. Commit `CHART_VERSIONS.yaml` alongside the patches if you changed a pin, since the
   patches only apply to the chart versions they were created against

## Troubleshooting

### Common Issues

1. **API Connection Errors**:
   - Check your TOKEN environment variable
   - Verify the API server is running and accessible

2. **UV Run Errors**:
   - If you get warnings about virtual environment paths, use `--active` flag:
     ```bash
     uv run --active wm register
     ```
     or activate the virtual environment manually:
     ```bash
     source .venv/bin/activate
     uv run wm register
     ```

### Debug Mode

To see more detailed logs:

```bash
uv run wm --debug register
```

## Environment Variables

- `TOKEN`: API token for authentication (required)
- `WM_API_URL`: API server URL (default: http://127.0.0.1:8001/v1)
- `WM_REGISTRY` / `WM_REGISTRY_NAMESPACE`: where the charts are published (default: `registry-1.docker.io` / `amdenterpriseai`)
- `WM_REGISTRY_USERNAME` / `WM_REGISTRY_PASSWORD`: Docker Hub login used for pulls, which CI sets to stay clear of the anonymous pull limit

See `.env.example` for a starting configuration.
