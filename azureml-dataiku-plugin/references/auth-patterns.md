# AzureML authentication patterns for Dataiku plugins

## Table of contents

- Recommended Dataiku preset shape
- Credential selection rules
- DefaultAzureCredential pattern
- Service principal pattern
- Managed identity pattern
- MLClient construction
- Security and error-handling rules

## Recommended Dataiku preset shape

Use a single preset or connection-style config object and pass it unchanged into shared Python helpers.

Suggested fields:

```json
{
  "auth_type": "service_principal",
  "tenant_id": "",
  "client_id": "",
  "client_secret": "",
  "managed_identity_client_id": "",
  "subscription_id": "",
  "resource_group": "",
  "workspace_name": "",
  "api_version": "2025-09-01",
  "online_endpoint_timeout_seconds": 60
}
```

Recommended UI mapping:

- `auth_type`: SELECT with `default`, `service_principal`, `managed_identity`
- `tenant_id`: STRING, visible for service principal
- `client_id`: STRING, visible for service principal and optional for user-assigned managed identity
- `client_secret`: PASSWORD, visible for service principal
- `managed_identity_client_id`: STRING, optional for user-assigned managed identity
- `subscription_id`, `resource_group`, `workspace_name`: STRING, always required

## Credential selection rules

Use this decision order:

1. Use `ClientSecretCredential` for automated DSS jobs, API node usage, and scenario execution.
2. Use `ManagedIdentityCredential` when DSS runs on Azure and the identity is already assigned the required RBAC roles.
3. Use `DefaultAzureCredential` for local development, quick tests, or environments where Azure CLI / developer identity is expected.

Do not rely on `DefaultAzureCredential` in unattended production jobs unless the credential chain is explicitly controlled and documented.

## DefaultAzureCredential pattern

Use for local development and short-lived diagnostics.

```python
from azure.identity import DefaultAzureCredential

credential = DefaultAzureCredential()
```

Implications:

- It can resolve credentials from environment variables, workload identity, managed identity, and developer tools such as Azure CLI.
- In a Dataiku server process, that flexibility can become ambiguity. Log which auth mode was intended even when the chain succeeds.
- If scoring uses `aad_token`, request the token for the `https://ml.azure.com/.default` scope.

## Service principal pattern

Use for predictable unattended execution.

```python
from azure.identity import ClientSecretCredential

credential = ClientSecretCredential(
    tenant_id=config["tenant_id"],
    client_id=config["client_id"],
    client_secret=config["client_secret"],
)
```

Requirements:

- The service principal must have Azure RBAC permissions on the workspace or endpoint scope.
- For online endpoint invocation with `aad_token`, the principal needs the endpoint scoring action.
- Rotate the client secret through the Dataiku preset or secret management workflow instead of editing plugin files.

## Managed identity pattern

Use for DSS deployments hosted on Azure VM, AKS, App Service, or similar Azure compute with managed identity enabled.

```python
from azure.identity import ManagedIdentityCredential

client_id = config.get("managed_identity_client_id") or None
credential = ManagedIdentityCredential(client_id=client_id)
```

Notes:

- Omit `client_id` for a system-assigned identity.
- Provide `managed_identity_client_id` for a user-assigned identity.
- Validate the identity path early by listing endpoints before attempting inference.

## MLClient construction

Build `MLClient` from the chosen credential and explicit workspace identifiers:

```python
from azure.ai.ml import MLClient

ml_client = MLClient(
    credential=credential,
    subscription_id=config["subscription_id"],
    resource_group_name=config["resource_group"],
    workspace_name=config["workspace_name"],
)
```

Prefer explicit identifiers over `MLClient.from_config()` inside Dataiku plugins because plugin code should not depend on local Azure config files.

## Token scopes and REST usage

Use separate token audiences for separate surfaces:

- Control-plane ARM REST calls: `https://management.azure.com/.default`
- Online scoring with Entra token: `https://ml.azure.com/.default`

For key-based online endpoints, call the control-plane `listKeys` operation first, then send the key to the scoring URI using the auth header convention adopted by the target endpoint integration code.

## Security and error-handling rules

- Fail fast when required fields for the selected auth mode are missing.
- Never log `client_secret`, bearer tokens, or endpoint keys.
- Redact credentials before including config snapshots in exceptions.
- Distinguish authentication from authorization:
  - `401`: credential or token problem
  - `403`: RBAC or policy problem
- Include the Azure workspace coordinates in all raised errors:
  - subscription ID
  - resource group
  - workspace name
