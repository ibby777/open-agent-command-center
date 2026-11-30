# Installation

Requirements: **Python 3.11 or newer**. No third-party packages; SQLite ships with Python.

## Option 1 — install the command

```sh
git clone https://github.com/ibby777/open-agent-command-center.git
cd open-agent-command-center
python3 -m venv .venv && . .venv/bin/activate     # recommended
python3 -m pip install .
oacc --version
oacc demo
```

## Option 2 — run from the source tree (no install)

```sh
git clone https://github.com/ibby777/open-agent-command-center.git
cd open-agent-command-center
PYTHONPATH=src python3 -m oacc demo
```

On Windows PowerShell: `$env:PYTHONPATH="src"; python -m oacc demo`.

## Create your organization

```sh
oacc init --home ./my-org          # or: export OACC_HOME=./my-org; oacc init
$EDITOR my-org/config/agents.toml  # your departments and agents
oacc --home ./my-org policy pin    # approve your edits
oacc --home ./my-org team
```

Keep `my-org/var/` out of version control (`oacc init` writes a `.gitignore` for it).

## Run the tests

```sh
PYTHONPATH=src:tests python3 -m unittest discover -s tests -v
```

## Connect a real model (optional)

1. Add a provider and a model to `config/models.toml` (see [configuration](configuration.md)).
2. If it needs a key, export it under the variable name you put in `api_key_env`. Never put keys in files
   inside the workspace.
3. `oacc policy pin`, then `oacc models mode live`, then `oacc models` to see the routing.
4. Set a hard spending limit on the key at the provider as well.

## Uninstall

`python3 -m pip uninstall open-agent-command-center` and delete the workspace directory.
