"""Create the Azure resources described in a TOML config where missing.

Usage: uv run python scripts/azure_setup.py config/azure.toml

Existing resources are left alone. A new deployment takes its model's format,
default version and default GlobalStandard capacity from the region's model
catalog, with automatic version upgrades switched off. Deployments absent from
the config are reported. A new storage account gets blob versioning and 30-day
soft delete. The Foundry account key and a one-year container SAS without
delete permission are stored in fnox as AZURE_API_KEY and
AZURE_STORAGE_SAS_TOKEN when fnox has none. Credentials come from `az login`.
"""

import subprocess
import sys
import tomllib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from azure.core.credentials import TokenCredential
from azure.core.exceptions import ResourceNotFoundError
from azure.identity import AzureCliCredential
from azure.mgmt.cognitiveservices import CognitiveServicesManagementClient
from azure.mgmt.cognitiveservices.models import Account, Deployment, Project
from azure.mgmt.resource.resources import ResourceManagementClient
from azure.mgmt.storage import StorageManagementClient
from azure.mgmt.storage.models import (
    BlobContainer,
    BlobServiceProperties,
    StorageAccountCreateParameters,
)
from azure.storage.blob import ContainerSasPermissions, generate_container_sas


def exists(getter: Callable[..., object], *args: str) -> bool:
    """Whether Azure finds the resource."""
    try:
        getter(*args)
    except ResourceNotFoundError:
        return False
    return True


def store_secret(name: str, make_value: Callable[[], str]) -> None:
    """Store a value in fnox under name, unless fnox has one."""
    if subprocess.run(["fnox", "get", name], capture_output=True).returncode:
        subprocess.run(["fnox", "set", name], input=make_value(), text=True, check=True)
        print(f"stored {name} in fnox")


def default_deployment(
    cs: CognitiveServicesManagementClient, loc: str, model: str
) -> Deployment:
    """Build a deployment of the model's catalog defaults in the region."""
    found = next(
        (
            entry["model"]
            for entry in cs.models.list(loc)
            if entry["kind"] == "AIServices"
            and entry["model"]["name"] == model
            and entry["model"].get("isDefaultVersion")
        ),
        None,
    )
    if found is None:
        sys.exit(f"{model} has no default version in the {loc} model catalog")
    sku = next(s for s in found["skus"] if s["name"] == "GlobalStandard")
    return Deployment(
        {
            "sku": {"name": sku["name"], "capacity": sku["capacity"]["default"]},
            "properties": {
                "model": {key: found[key] for key in ("format", "name", "version")},
                "versionUpgradeOption": "NoAutoUpgrade",
            },
        }
    )


def setup_foundry(cfg: dict, credential: TokenCredential, config: Path) -> None:
    """Create the Foundry account, project and deployments where missing."""
    rg, name, project = cfg["resource_group"], cfg["account"], cfg["project"]
    loc, tags = cfg["location"], cfg["tags"]
    cs = CognitiveServicesManagementClient(credential, cfg["subscription_id"])

    if not exists(cs.accounts.get, rg, name):
        account = Account(
            {
                "location": loc,
                "kind": "AIServices",
                "sku": {"name": "S0"},
                "tags": tags,
                "identity": {"type": "SystemAssigned"},
                "properties": {
                    "customSubDomainName": name,
                    "allowProjectManagement": True,
                },
            }
        )
        cs.accounts.begin_create(rg, name, account).result()
        print(f"created account {name}")

    if not exists(cs.projects.get, rg, name, project):
        body = {"location": loc, "tags": tags, "identity": {"type": "SystemAssigned"}}
        cs.projects.begin_create(rg, name, project, Project(body)).result()
        print(f"created project {project}")

    deployed = {d["name"] for d in cs.deployments.list(rg, name)}
    for model in cfg["deployments"]:
        if model in deployed:
            continue
        deployment = default_deployment(cs, loc, model)
        cs.deployments.begin_create_or_update(rg, name, model, deployment).result()
        print(f"created deployment {model}: {deployment.as_dict()}")
    for extra in deployed - set(cfg["deployments"]):
        print(f"deployment {extra} exists in Azure but not in {config}")

    store_secret("AZURE_API_KEY", lambda: cs.accounts.list_keys(rg, name)["key1"])
    print(f"endpoint: {cs.accounts.get(rg, name)['properties']['endpoint']}")


def setup_storage(cfg: dict, credential: TokenCredential) -> None:
    """Create the storage account and container where missing."""
    rg, loc, tags = cfg["resource_group"], cfg["location"], cfg["tags"]
    name, container = cfg["storage"]["account"], cfg["storage"]["container"]
    storage = StorageManagementClient(credential, cfg["subscription_id"])

    if not exists(storage.storage_accounts.get_properties, rg, name):
        account = StorageAccountCreateParameters(
            {
                "location": loc,
                "kind": "StorageV2",
                "sku": {"name": "Standard_LRS"},
                "tags": tags,
                "properties": {
                    "supportsHttpsTrafficOnly": True,
                    "minimumTlsVersion": "TLS1_2",
                    "allowBlobPublicAccess": False,
                },
            }
        )
        storage.storage_accounts.begin_create(rg, name, account).result()
        retention = {"enabled": True, "days": 30}
        blob_service = BlobServiceProperties(
            {
                "properties": {
                    "isVersioningEnabled": True,
                    "deleteRetentionPolicy": retention,
                    "containerDeleteRetentionPolicy": retention,
                }
            }
        )
        storage.blob_services.set_service_properties(rg, name, blob_service)
        print(f"created storage account {name}")

    if not exists(storage.blob_containers.get, rg, name, container):
        storage.blob_containers.create(rg, name, container, BlobContainer({}))
        print(f"created container {container}")

    def container_sas() -> str:
        key = storage.storage_accounts.list_keys(rg, name)["keys"][0]["value"]
        permission = ContainerSasPermissions(
            read=True, add=True, create=True, write=True, list=True
        )
        expiry = datetime.now(UTC) + timedelta(days=365)
        return generate_container_sas(
            name,
            container,
            account_key=key,
            permission=permission,
            expiry=expiry,
            protocol="https",
        )

    store_secret("AZURE_STORAGE_SAS_TOKEN", container_sas)


def main() -> None:
    """Apply the config file given as the first argument."""
    config = Path(sys.argv[1])
    cfg = tomllib.loads(config.read_text())
    rg, loc, tags = cfg["resource_group"], cfg["location"], cfg["tags"]
    credential = AzureCliCredential()
    groups = ResourceManagementClient(credential, cfg["subscription_id"])
    if not groups.resource_groups.check_existence(rg):
        groups.resource_groups.create_or_update(rg, {"location": loc, "tags": tags})
        print(f"created resource group {rg}")
    setup_foundry(cfg, credential, config)
    setup_storage(cfg, credential)


if __name__ == "__main__":
    main()
