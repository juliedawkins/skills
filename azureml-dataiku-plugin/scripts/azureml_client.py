from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

import pandas as pd
import requests
from azure.ai.ml import Input, MLClient
from azure.core.exceptions import ClientAuthenticationError, HttpResponseError, ResourceNotFoundError
from azure.identity import ClientSecretCredential, DefaultAzureCredential, ManagedIdentityCredential


LOGGER = logging.getLogger(__name__)

DEFAULT_ARM_API_VERSION = "2025-09-01"
LIST_KEYS_API_VERSION = "2025-12-01"
TRANSIENT_STATUS_CODES = {408, 429, 500, 502, 503, 504}


@dataclass
class AzureMLWorkspaceConfig:
    auth_type: str
    subscription_id: str
    resource_group: str
    workspace_name: str
    tenant_id: Optional[str] = None
    client_id: Optional[str] = None
    client_secret: Optional[str] = None
    managed_identity_client_id: Optional[str] = None
    api_version: str = DEFAULT_ARM_API_VERSION
    online_endpoint_timeout_seconds: int = 60

    @classmethod
    def from_dict(cls, config: Dict[str, Any]) -> "AzureMLWorkspaceConfig":
        return cls(
            auth_type=(config.get("auth_type") or "default").strip().lower(),
            subscription_id=_required(config, "subscription_id"),
            resource_group=_required(config, "resource_group"),
            workspace_name=_required(config, "workspace_name"),
            tenant_id=_optional(config, "tenant_id"),
            client_id=_optional(config, "client_id"),
            client_secret=_optional(config, "client_secret"),
            managed_identity_client_id=_optional(config, "managed_identity_client_id"),
            api_version=(config.get("api_version") or DEFAULT_ARM_API_VERSION).strip(),
            online_endpoint_timeout_seconds=int(config.get("online_endpoint_timeout_seconds") or 60),
        )


class AzureMLClientWrapper:
    def __init__(self, raw_config: Dict[str, Any]):
        self.config = AzureMLWorkspaceConfig.from_dict(raw_config)
        self.credential = self._build_credential()
        self.ml_client = MLClient(
            credential=self.credential,
            subscription_id=self.config.subscription_id,
            resource_group_name=self.config.resource_group,
            workspace_name=self.config.workspace_name,
        )

    def list_online_endpoints(
        self,
        *,
        include_deployments: bool = True,
        include_credentials: bool = False,
    ) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        for endpoint in self.ml_client.online_endpoints.list():
            record = {
                "endpoint_type": "online",
                "name": endpoint.name,
                "kind": getattr(endpoint, "kind", None),
                "auth_mode": getattr(endpoint, "auth_mode", None),
                "provisioning_state": getattr(endpoint, "provisioning_state", None),
                "scoring_uri": getattr(endpoint, "scoring_uri", None),
                "traffic": getattr(endpoint, "traffic", None),
            }
            if include_deployments:
                record["deployments"] = [
                    {
                        "name": deployment.name,
                        "provisioning_state": getattr(deployment, "provisioning_state", None),
                    }
                    for deployment in self.ml_client.online_deployments.list(endpoint_name=endpoint.name)
                ]
            if include_credentials:
                record["credentials"] = self.get_online_endpoint_credentials(endpoint.name)
            records.append(record)
        return records

    def list_batch_endpoints(self, *, include_deployments: bool = True) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        for endpoint in self.ml_client.batch_endpoints.list():
            record = {
                "endpoint_type": "batch",
                "name": endpoint.name,
                "auth_mode": getattr(endpoint, "auth_mode", None),
                "provisioning_state": getattr(endpoint, "provisioning_state", None),
                "scoring_uri": getattr(endpoint, "scoring_uri", None),
                "defaults": _to_jsonable(getattr(endpoint, "defaults", None)),
            }
            if include_deployments:
                record["deployments"] = [
                    {
                        "name": deployment.name,
                        "provisioning_state": getattr(deployment, "provisioning_state", None),
                    }
                    for deployment in self.ml_client.batch_deployments.list(endpoint_name=endpoint.name)
                ]
            records.append(record)
        return records

    def get_online_endpoint_metadata(
        self,
        endpoint_name: str,
        *,
        include_credentials: bool = False,
    ) -> Dict[str, Any]:
        endpoint = self.ml_client.online_endpoints.get(endpoint_name)
        metadata = {
            "endpoint_type": "online",
            "name": endpoint.name,
            "kind": getattr(endpoint, "kind", None),
            "auth_mode": getattr(endpoint, "auth_mode", None),
            "provisioning_state": getattr(endpoint, "provisioning_state", None),
            "scoring_uri": getattr(endpoint, "scoring_uri", None),
            "traffic": getattr(endpoint, "traffic", None),
            "deployments": [
                {
                    "name": deployment.name,
                    "provisioning_state": getattr(deployment, "provisioning_state", None),
                }
                for deployment in self.ml_client.online_deployments.list(endpoint_name=endpoint_name)
            ],
        }
        if include_credentials:
            metadata["credentials"] = self.get_online_endpoint_credentials(endpoint_name)
        return metadata

    def get_batch_endpoint_metadata(self, endpoint_name: str) -> Dict[str, Any]:
        endpoint = self.ml_client.batch_endpoints.get(endpoint_name)
        return {
            "endpoint_type": "batch",
            "name": endpoint.name,
            "auth_mode": getattr(endpoint, "auth_mode", None),
            "provisioning_state": getattr(endpoint, "provisioning_state", None),
            "scoring_uri": getattr(endpoint, "scoring_uri", None),
            "defaults": _to_jsonable(getattr(endpoint, "defaults", None)),
            "deployments": [
                {
                    "name": deployment.name,
                    "provisioning_state": getattr(deployment, "provisioning_state", None),
                }
                for deployment in self.ml_client.batch_deployments.list(endpoint_name=endpoint_name)
            ],
        }

    def get_online_endpoint_credentials(self, endpoint_name: str) -> Dict[str, Any]:
        credentials = self.ml_client.online_endpoints.get_keys(endpoint_name)
        return _to_jsonable(credentials)

    def invoke_online_endpoint_sdk(
        self,
        endpoint_name: str,
        payload: Dict[str, Any],
        *,
        deployment_name: Optional[str] = None,
    ) -> Any:
        request_path = None
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
                json.dump(payload, handle)
                request_path = handle.name
            result = self.ml_client.online_endpoints.invoke(
                endpoint_name=endpoint_name,
                deployment_name=deployment_name,
                request_file=request_path,
            )
            return _parse_possible_json(result)
        except (ClientAuthenticationError, HttpResponseError, ResourceNotFoundError) as exc:
            raise self._format_sdk_error(
                exc,
                operation="invoke_online_endpoint_sdk",
                endpoint_name=endpoint_name,
            ) from exc
        finally:
            if request_path and os.path.exists(request_path):
                os.unlink(request_path)

    def invoke_online_endpoint_rest(
        self,
        scoring_uri: str,
        payload: Dict[str, Any],
        *,
        token: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout_seconds: Optional[int] = None,
        max_retries: int = 3,
    ) -> Any:
        if not token and not api_key:
            raise ValueError("Provide either token or api_key for REST scoring.")

        headers = {"Content-Type": "application/json"}
        headers["Authorization"] = f"Bearer {token or api_key}"

        timeout_value = timeout_seconds or self.config.online_endpoint_timeout_seconds
        for attempt in range(1, max_retries + 1):
            response = requests.post(
                scoring_uri,
                headers=headers,
                json=payload,
                timeout=timeout_value,
            )
            if response.status_code in TRANSIENT_STATUS_CODES and attempt < max_retries:
                delay_seconds = min(2 ** (attempt - 1), 8)
                LOGGER.warning(
                    "Transient AzureML scoring failure on attempt %s/%s for %s: status=%s",
                    attempt,
                    max_retries,
                    scoring_uri,
                    response.status_code,
                )
                time.sleep(delay_seconds)
                continue
            self._raise_for_http_error(
                response,
                operation="invoke_online_endpoint_rest",
                endpoint_name=scoring_uri,
            )
            return _parse_possible_json(response.text)

        raise RuntimeError(f"Failed to invoke scoring URI after {max_retries} attempts: {scoring_uri}")

    def invoke_batch_endpoint(
        self,
        endpoint_name: str,
        input_uri: str,
        *,
        input_name: str = "input_data",
        deployment_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        try:
            job = self.ml_client.batch_endpoints.invoke(
                endpoint_name=endpoint_name,
                deployment_name=deployment_name,
                inputs={input_name: Input(path=input_uri)},
            )
            return _to_jsonable(job)
        except (ClientAuthenticationError, HttpResponseError, ResourceNotFoundError) as exc:
            raise self._format_sdk_error(
                exc,
                operation="invoke_batch_endpoint",
                endpoint_name=endpoint_name,
            ) from exc

    def list_online_endpoints_rest(self) -> List[Dict[str, Any]]:
        url = self._management_url("onlineEndpoints", api_version=self.config.api_version)
        payload = self._request_json("GET", url, scope="https://management.azure.com/.default")
        return payload.get("value", [])

    def list_batch_endpoints_rest(self) -> List[Dict[str, Any]]:
        url = self._management_url("batchEndpoints", api_version=self.config.api_version)
        payload = self._request_json("GET", url, scope="https://management.azure.com/.default")
        return payload.get("value", [])

    def list_online_endpoint_keys_rest(self, endpoint_name: str) -> Dict[str, Any]:
        url = self._management_url(
            f"onlineEndpoints/{endpoint_name}/listKeys",
            api_version=LIST_KEYS_API_VERSION,
        )
        return self._request_json("POST", url, scope="https://management.azure.com/.default")

    def dataframe_to_payload(self, df: pd.DataFrame) -> Dict[str, Any]:
        return {
            "input_data": {
                "columns": list(df.columns),
                "data": df.where(df.notna(), None).values.tolist(),
            }
        }

    def response_to_dataframe(self, response: Any) -> pd.DataFrame:
        if isinstance(response, pd.DataFrame):
            return response
        if isinstance(response, list):
            return pd.DataFrame(response)
        if isinstance(response, dict):
            if "predictions" in response:
                predictions = response["predictions"]
                if isinstance(predictions, list):
                    return pd.DataFrame(predictions)
                return pd.DataFrame([{"prediction": predictions}])
            return pd.DataFrame([response])
        return pd.DataFrame([{"result": response}])

    def get_data_plane_token(self) -> str:
        access_token = self.credential.get_token("https://ml.azure.com/.default")
        return access_token.token

    def _build_credential(self) -> Any:
        auth_type = self.config.auth_type
        if auth_type == "default":
            return DefaultAzureCredential()
        if auth_type == "service_principal":
            return ClientSecretCredential(
                tenant_id=_required_dataclass(self.config, "tenant_id"),
                client_id=_required_dataclass(self.config, "client_id"),
                client_secret=_required_dataclass(self.config, "client_secret"),
            )
        if auth_type == "managed_identity":
            return ManagedIdentityCredential(client_id=self.config.managed_identity_client_id or None)
        raise ValueError(f"Unsupported auth_type: {auth_type}")

    def _management_url(self, resource_suffix: str, *, api_version: str) -> str:
        return (
            f"https://management.azure.com/subscriptions/{self.config.subscription_id}"
            f"/resourceGroups/{self.config.resource_group}"
            f"/providers/Microsoft.MachineLearningServices/workspaces/{self.config.workspace_name}"
            f"/{resource_suffix}?api-version={api_version}"
        )

    def _request_json(self, method: str, url: str, *, scope: str, timeout_seconds: Optional[int] = None) -> Dict[str, Any]:
        token = self.credential.get_token(scope).token
        response = requests.request(
            method=method,
            url=url,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            timeout=timeout_seconds or self.config.online_endpoint_timeout_seconds,
        )
        self._raise_for_http_error(response, operation=method, endpoint_name=url)
        return response.json()

    def _raise_for_http_error(self, response: requests.Response, *, operation: str, endpoint_name: str) -> None:
        if response.ok:
            return
        message = (
            f"AzureML HTTP error during {operation}. "
            f"status={response.status_code} endpoint={endpoint_name} "
            f"workspace={self.config.workspace_name} auth_type={self.config.auth_type}"
        )
        if response.status_code == 401:
            raise PermissionError(f"{message}. Check credential validity or token audience.")
        if response.status_code == 403:
            raise PermissionError(f"{message}. Check Azure RBAC permissions.")
        if response.status_code == 404:
            raise FileNotFoundError(f"{message}. Check workspace, endpoint, or deployment names.")
        if response.status_code == 422:
            raise ValueError(f"{message}. Payload shape does not match the endpoint contract.")
        raise RuntimeError(f"{message}. Response body={_truncate(response.text)}")

    def _format_sdk_error(self, exc: Exception, *, operation: str, endpoint_name: str) -> RuntimeError:
        message = (
            f"AzureML SDK error during {operation}. endpoint={endpoint_name} "
            f"workspace={self.config.workspace_name} auth_type={self.config.auth_type}: {exc}"
        )
        return RuntimeError(message)


def _required(config: Dict[str, Any], key: str) -> str:
    value = config.get(key)
    if value is None or str(value).strip() == "":
        raise ValueError(f"Missing required config value: {key}")
    return str(value).strip()


def _optional(config: Dict[str, Any], key: str) -> Optional[str]:
    value = config.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _required_dataclass(config: AzureMLWorkspaceConfig, key: str) -> str:
    value = getattr(config, key)
    if value is None or str(value).strip() == "":
        raise ValueError(f"Missing required config value for auth_type={config.auth_type}: {key}")
    return str(value).strip()


def _to_jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool, list, dict)):
        return value
    if hasattr(value, "as_dict"):
        return value.as_dict()
    if hasattr(value, "__dict__"):
        return {
            item_key: _to_jsonable(item_value)
            for item_key, item_value in value.__dict__.items()
            if not item_key.startswith("_")
        }
    return str(value)


def _truncate(text: str, limit: int = 500) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "...<truncated>"


def _parse_possible_json(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def endpoints_to_dataframe(records: Iterable[Dict[str, Any]]) -> pd.DataFrame:
    return pd.DataFrame(list(records))
