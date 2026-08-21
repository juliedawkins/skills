---
name: azureml-dataiku-plugin
description: Build Dataiku DSS plugins or Python scripts that authenticate with Azure Machine Learning, list online or batch endpoints, fetch endpoint metadata, or invoke AzureML inference endpoints. Use when developing Dataiku custom recipes, runnables, scenarios, agent tools, or shared Python helpers that must integrate with AzureML through azure-ai-ml v2, azure-identity, or direct REST calls.
---

# AzureML Dataiku Plugin

Use this skill to implement Azure Machine Learning integration inside a Dataiku DSS plugin, recipe, scenario, or shared `python-lib` helper.

## Follow this workflow

1. Identify the Dataiku component boundary first.
   - Use `custom-recipes/` when the feature transforms datasets and writes tabular output.
   - Use `python-runnables/` when the feature is an admin or scenario action such as endpoint discovery, validation, or ad hoc scoring.
   - Use `python-agent-tools/` when the feature exposes inference as an LLM tool.
   - Put reusable AzureML code in `python-lib/` and keep component files thin.

2. Choose the authentication mode before writing endpoint code.
   - Read [references/auth-patterns.md](references/auth-patterns.md).
   - Prefer `ClientSecretCredential` for unattended plugin execution.
   - Use `ManagedIdentityCredential` only when DSS runs on Azure infrastructure with the required identity assigned.
   - Use `DefaultAzureCredential` mainly for local development, tests, or tightly controlled environments.

3. Choose the access path per operation.
   - Use `MLClient` for workspace-scoped discovery, endpoint metadata, deployment enumeration, and batch endpoint invocation.
   - Use direct HTTP calls for lightweight online scoring when only a `scoring_uri` and a key or bearer token are needed.
   - Read [references/endpoint-operations.md](references/endpoint-operations.md) before mixing SDK and REST calls.

4. Normalize Dataiku input and output contracts.
   - Convert incoming Dataiku `pandas.DataFrame` objects to explicit JSON payloads.
   - Return structured dictionaries or `pandas.DataFrame` objects instead of raw response text whenever the caller expects tabular output.
   - Preserve the original request payload in debug logs only after redacting secrets and truncating large bodies.

5. Handle AzureML failures explicitly.
   - Map `401` and `403` to authentication or RBAC misconfiguration.
   - Map `404` to wrong workspace, endpoint name, deployment name, or region mismatch.
   - Map `422` to payload schema mismatch; include the endpoint name and a compact view of the rejected payload shape.
   - Retry only transient failures such as `408`, `429`, and `5xx`. Do not retry `401`, `403`, `404`, or `422`.

## Use the bundled resources

- Read [references/auth-patterns.md](references/auth-patterns.md) when wiring Dataiku preset fields to Azure credentials.
- Read [references/endpoint-operations.md](references/endpoint-operations.md) when implementing endpoint listing, metadata extraction, or scoring.
- Reuse [scripts/azureml_client.py](scripts/azureml_client.py) as the shared helper module. Copy it into the plugin's `python-lib/` package or adapt it in place.

## Apply the Dataiku credential pattern

Store Azure settings in a plugin preset or authentication UI, then pass the resulting config dictionary into a shared helper. Use stable field names:

- `auth_type`: `default`, `service_principal`, or `managed_identity`
- `tenant_id`
- `client_id`
- `client_secret`
- `managed_identity_client_id`
- `subscription_id`
- `resource_group`
- `workspace_name`
- `api_version` for REST control-plane calls when an explicit override is needed
- `online_endpoint_timeout_seconds`

Avoid hardcoding secrets in recipe code, runnable code, notebooks, or plugin manifests.

## Keep the plugin code environment minimal and explicit

Declare these dependencies in `code-env/python/spec/requirements.txt` or the equivalent plugin code env specification:

```text
azure-ai-ml
azure-identity
requests
pandas
```

Add `azure-core` only if the environment does not resolve it transitively.

## Implement with these rules

- Keep AzureML client creation in one helper function or class.
- Use `logging.getLogger(__name__)`, not `print()`.
- Raise actionable errors that mention the auth mode, workspace, endpoint name, and operation.
- For SDK invocation of online endpoints, write JSON to a temporary request file because `MLClient.online_endpoints.invoke()` accepts `request_file` rather than an in-memory payload object.
- For REST scoring, set `Authorization: Bearer <token>` for `aad_token` or `aml_token`, and `Authorization: Bearer <key>` only if the endpoint explicitly expects bearer-style key auth in your client convention; otherwise use the configured header required by the calling surface. When in doubt, keep the auth header construction localized and configurable.
- Prefer direct REST scoring when plugin code must stay lightweight or avoid broader SDK object lifecycles.

## Validate before handoff

1. Verify the credential path independently from endpoint invocation.
2. List endpoints successfully before attempting to score.
3. Fetch endpoint metadata and confirm `scoring_uri`, `auth_mode`, `traffic`, and deployment names.
4. Invoke with a one-row payload first, then scale to DataFrame-sized batches.
5. Return a DataFrame with deterministic column names.
