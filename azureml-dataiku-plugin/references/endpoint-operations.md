# AzureML endpoint operations for Dataiku plugins

## Table of contents

- Workspace client setup
- List online endpoints with SDK
- List batch endpoints with SDK
- Get endpoint metadata and deployments
- Invoke managed online endpoints with SDK
- Invoke online scoring URI with direct HTTP
- Invoke batch endpoints with SDK
- Convert DataFrames to inference payloads
- Handle common failures

## Workspace client setup

Build one shared helper and reuse it across recipes, runnables, and agent tools.

```python
from azure.ai.ml import MLClient
from azure.identity import DefaultAzureCredential

ml_client = MLClient(
    credential=DefaultAzureCredential(),
    subscription_id=subscription_id,
    resource_group_name=resource_group,
    workspace_name=workspace_name,
)
```

Replace `DefaultAzureCredential` with the production credential selected in the preset.

## List online endpoints with SDK

Use the SDK for endpoint discovery because it returns typed endpoint objects and keeps workspace routing explicit.

```python
online_endpoints = []
for endpoint in ml_client.online_endpoints.list():
    online_endpoints.append({
        "name": endpoint.name,
        "kind": getattr(endpoint, "kind", None),
        "auth_mode": getattr(endpoint, "auth_mode", None),
        "provisioning_state": getattr(endpoint, "provisioning_state", None),
        "scoring_uri": getattr(endpoint, "scoring_uri", None),
        "traffic": getattr(endpoint, "traffic", None),
    })
```

To enrich the result, enumerate deployments separately:

```python
deployments = []
for deployment in ml_client.online_deployments.list(endpoint_name=endpoint.name):
    deployments.append({
        "name": deployment.name,
        "provisioning_state": getattr(deployment, "provisioning_state", None),
        "endpoint_name": endpoint.name,
    })
```

## List batch endpoints with SDK

```python
batch_endpoints = []
for endpoint in ml_client.batch_endpoints.list():
    batch_endpoints.append({
        "name": endpoint.name,
        "auth_mode": getattr(endpoint, "auth_mode", None),
        "provisioning_state": getattr(endpoint, "provisioning_state", None),
        "scoring_uri": getattr(endpoint, "scoring_uri", None),
        "defaults": getattr(endpoint, "defaults", None),
    })
```

List batch deployments separately:

```python
deployments = []
for deployment in ml_client.batch_deployments.list(endpoint_name=endpoint.name):
    deployments.append({
        "name": deployment.name,
        "endpoint_name": endpoint.name,
        "provisioning_state": getattr(deployment, "provisioning_state", None),
    })
```

## Get endpoint metadata and deployments

Use this pattern for a custom Dataiku runnable or admin diagnostic action:

```python
endpoint = ml_client.online_endpoints.get(endpoint_name)
keys_or_token = ml_client.online_endpoints.get_keys(endpoint_name)
deployments = list(ml_client.online_deployments.list(endpoint_name=endpoint_name))
```

Capture:

- endpoint name
- auth mode
- provisioning state
- scoring URI
- traffic split
- deployment names and states
- keys or token metadata only when the caller is explicitly authorized to view them

Do not return secrets by default in a UI-facing table. Expose them only in controlled admin flows.

## Invoke managed online endpoints with SDK

The SDK `invoke()` API expects a request file path for online endpoints. Write the payload to a temporary JSON file, invoke, then delete the file.

```python
import json
import os
import tempfile

payload = {
    "input_data": {
        "columns": ["feature_a", "feature_b"],
        "data": [[1.0, 2.0], [3.0, 4.0]]
    }
}

fd, request_path = tempfile.mkstemp(suffix=".json")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)

    result = ml_client.online_endpoints.invoke(
        endpoint_name=endpoint_name,
        deployment_name=deployment_name,
        request_file=request_path,
    )
finally:
    os.unlink(request_path)
```

Use this path when plugin code already depends on `azure-ai-ml` and you want the SDK to manage endpoint routing.

## Invoke online scoring URI with direct HTTP

Use direct HTTP for lightweight scoring helpers.

```python
import requests

headers = {
    "Content-Type": "application/json",
    "Authorization": f"Bearer {token_or_key}",
}

response = requests.post(
    scoring_uri,
    headers=headers,
    json=payload,
    timeout=60,
)
response.raise_for_status()
result = response.json()
```

Use this approach when:

- the plugin only needs inference, not endpoint administration
- the scoring URI is already known
- startup cost or object graph size matters

If the endpoint uses `aad_token`, acquire a token for `https://ml.azure.com/.default`.

## Invoke batch endpoints with SDK

Batch invocation is different from online scoring. It creates a job rather than returning predictions inline.

```python
from azure.ai.ml import Input

job = ml_client.batch_endpoints.invoke(
    endpoint_name=endpoint_name,
    deployment_name=deployment_name,
    inputs={
        "input_data": Input(path=input_uri)
    },
)
```

Treat the returned object as job metadata and poll or inspect downstream rather than expecting a DataFrame immediately.

## SDK v2 vs REST comparisons

### List online endpoints

SDK:

```python
list(ml_client.online_endpoints.list())
```

REST:

```python
import requests

url = (
    f"https://management.azure.com/subscriptions/{subscription_id}"
    f"/resourceGroups/{resource_group}"
    f"/providers/Microsoft.MachineLearningServices/workspaces/{workspace_name}"
    f"/onlineEndpoints?api-version=2025-09-01"
)

response = requests.get(
    url,
    headers={"Authorization": f"Bearer {arm_token}"},
    timeout=60,
)
response.raise_for_status()
items = response.json()["value"]
```

### List batch endpoints

SDK:

```python
list(ml_client.batch_endpoints.list())
```

REST:

```python
url = (
    f"https://management.azure.com/subscriptions/{subscription_id}"
    f"/resourceGroups/{resource_group}"
    f"/providers/Microsoft.MachineLearningServices/workspaces/{workspace_name}"
    f"/batchEndpoints?api-version=2025-09-01"
)

response = requests.get(
    url,
    headers={"Authorization": f"Bearer {arm_token}"},
    timeout=60,
)
response.raise_for_status()
items = response.json()["value"]
```

### Get online endpoint keys

SDK:

```python
credentials = ml_client.online_endpoints.get_keys(endpoint_name)
```

REST:

```python
url = (
    f"https://management.azure.com/subscriptions/{subscription_id}"
    f"/resourceGroups/{resource_group}"
    f"/providers/Microsoft.MachineLearningServices/workspaces/{workspace_name}"
    f"/onlineEndpoints/{endpoint_name}/listKeys?api-version=2025-12-01"
)

response = requests.post(
    url,
    headers={"Authorization": f"Bearer {arm_token}"},
    timeout=60,
)
response.raise_for_status()
keys = response.json()
```

## Convert DataFrames to inference payloads

For tabular models, use a stable JSON shape:

```python
def dataframe_to_azureml_payload(df):
    return {
        "input_data": {
            "columns": list(df.columns),
            "data": df.where(df.notna(), None).values.tolist(),
        }
    }
```

For endpoints built from MLflow models, the deployed scoring script might expect a different schema such as `{"inputs": [...]}` or a tensor-style payload. Match the payload to the deployed endpoint contract, not to a generic template.

## Parse responses into DataFrames

Use defensive normalization because online endpoints may return:

- a list of records
- a dictionary with `predictions`
- a scalar or string

Pattern:

```python
import pandas as pd

def response_to_dataframe(result):
    if isinstance(result, list):
        return pd.DataFrame(result)
    if isinstance(result, dict) and "predictions" in result:
        preds = result["predictions"]
        return pd.DataFrame(preds if isinstance(preds, list) else [preds])
    return pd.DataFrame([{"result": result}])
```

## Handle common failures

- `401 Unauthorized`: wrong credential type, expired token, wrong token audience, or invalid secret
- `403 Forbidden`: missing RBAC permission to list endpoints, get keys, or score with `aad_token`
- `404 Not Found`: wrong endpoint name, wrong workspace, wrong deployment name, or stale scoring URI
- `422 Unprocessable Entity`: payload columns, types, or nesting do not match the deployment contract
- `408`, `429`, `500`, `502`, `503`, `504`: retry with bounded exponential backoff
