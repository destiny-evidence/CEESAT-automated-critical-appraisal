# CEESAT-automated-critical-appraisal

## Getting started

Install mise, which we use to manage development tools, and activate it in your shell,
then open a new terminal.
On macOS and Linux (replace `zsh` with `bash` or `fish` to match your shell):

```sh
curl -fsSL https://mise.run/zsh | sh
```

On Windows, in PowerShell:

```powershell
irm https://mise.run/powershell | iex
if (-not (Test-Path $PROFILE)) { New-Item -ItemType File -Path $PROFILE -Force | Out-Null }
Add-Content -Path $PROFILE -Value '(& mise activate pwsh) | Out-String | Invoke-Expression'
```

Then use mise to install the other tools we need, uv for Python and fnox for secrets:

```sh
mise trust
mise install
```

Now use uv to set up your Python environment with all required dependencies:

```sh
uv sync
```

## Getting data

`data/raw` holds the full texts and supplementary material of the assessed reviews,
and `data/gold-standard` holds the CEEDER spreadsheet of human CEESAT ratings and the CEESAT guidance.

The data is stored in Azure Blob Storage, and access needs a token that is encrypted in `fnox.toml`.
Send your public SSH key to Max Callaghan,
or open a pull request adding it to `providers.age.recipients` in `fnox.toml`.
You can decrypt the token once the secrets have been re-encrypted with you as a recipient.

fnox decrypts with your private SSH key, which it expects at `~/.ssh/id_ed25519`.
The public key you send for access must be the one that matches it.
If you don't have one, create it with `ssh-keygen -t ed25519`.

Then pull the data:

```sh
fnox exec -- uv run dvc pull
```

## Using deet

```sh
uv run deet --help
```

## Branches and pull requests

`main` is protected: changes reach it only through a pull request,
and the pre-commit hooks refuse local commits to `main`.

Start each piece of work on a new branch from an up-to-date `main`:

```sh
git switch main
git pull
git switch -c short-descriptive-name
```

Keep a branch to one topic, and open a pull request into `main` when it is ready.
No approving review is required, but ask for one when the change affects other people's work,

Delete the branch once the pull request is merged.

Push DVC-tracked data before committing the `.dvc` files that point to it;
the pre-commit hooks check this.

## Development

Pre-commit hooks run code quality checks before each commit.
Register the hooks with git once after cloning:

```sh
uv run prek install
```

The hooks then run on every commit.
They lint and type-check the Python code, refuse commits to `main`,
and check that DVC-tracked data has been pushed to Azure, which needs the fnox setup above.

Run all checks on the whole repository with:

```sh
uv run prek run --all-files
```
