"""Create the Azure Foundry resources described in a TOML config where missing.

Usage: uv run python scripts/azure_setup.py config/azure.toml

Existing resources are left alone. A new deployment takes its model's format,
default version and default GlobalStandard capacity from the region's model
catalog, with automatic version upgrades switched off. Deployments absent from
the config are reported. The account key is stored in fnox as AZURE_API_KEY
when fnox has none. Credentials come from `az login`.
"""

import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path

from azure.core.exceptions import ResourceNotFoundError
from azure.identity import AzureCliCredential
from azure.mgmt.cognitiveservices import CognitiveServicesManagementClient
from azure.mgmt.cognitiveservices.models import Account, Deployment, Project
from azure.mgmt.resource.resources import ResourceManagementClient


def exists(getter: Callable[..., object], *args: str) -> bool:
    """Whether Azure finds the resource."""
    try:
        getter(*args)
    except ResourceNotFoundError:
        return False
    return True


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


def main() -> None:
    """Apply the config file given as the first argument."""
    config = Path(sys.argv[1])
    cfg = tomllib.loads(config.read_text())
    rg, name, project = cfg["resource_group"], cfg["account"], cfg["project"]
    loc, tags, sub = cfg["location"], cfg["tags"], cfg["subscription_id"]
    credential = AzureCliCredential()
    cs = CognitiveServicesManagementClient(credential, sub)
    groups = ResourceManagementClient(credential, sub).resource_groups

    if not groups.check_existence(rg):
        groups.create_or_update(rg, {"location": loc, "tags": tags})
        print(f"created resource group {rg}")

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

    fnox_get = ["fnox", "get", "AZURE_API_KEY"]
    if subprocess.run(fnox_get, capture_output=True, check=False).returncode:
        key = cs.accounts.list_keys(rg, name)["key1"]
        fnox_set = ["fnox", "set", "AZURE_API_KEY"]
        subprocess.run(fnox_set, input=key, text=True, check=True)
        print("stored the account key in fnox as AZURE_API_KEY")

    print(f"endpoint: {cs.accounts.get(rg, name)['properties']['endpoint']}")


if __name__ == "__main__":
    main()
