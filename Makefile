.DEFAULT_GOAL := help

PYTHON ?= python3
NODE ?= node
NPM ?= npm
DSH ?= dsh
DSH_PROFILE ?= desktop
DIST_DIR ?= $(CURDIR)/dist
DISTRIBUTION ?= $(CURDIR)
ENVIRONMENT ?=
BACKEND ?=

PLUGIN := hgkda/harness-plugin
export PYTHONDONTWRITEBYTECODE := 1

.PHONY: help dsh-deps dsh-check dsh-test dsh-pack dsh-install dsh-list dsh-discover dsh-configure dsh-doctor

help:
	@printf '%s\n' \
	  'HG-KDA dsh plugin targets (run from the repository root)' \
	  '  dsh-deps       Check Python 3.10+, Node.js 18+, and npm' \
	  '  dsh-check      Check dependencies, JavaScript syntax, versions, and MCP imports' \
	  '  dsh-test       Run offline plugin tests' \
	  '  dsh-pack       Check, test, and create the npm archive in DIST_DIR' \
	  '  dsh-install    Pack and install into DSH_PROFILE (default desktop)' \
	  '  dsh-list       List plugins in DSH_PROFILE' \
	  '  dsh-discover   Probe the control host for device environment fields' \
	  '  dsh-configure  Discover and save the environment, or use an existing ENVIRONMENT file' \
	  '  dsh-doctor     Inspect the configured runtime and device environment' \
	  'Overrides: PYTHON NODE NPM DSH DSH_PROFILE DIST_DIR DISTRIBUTION ENVIRONMENT BACKEND' \
	  'DSH and NPM may be commands with arguments. Other tool variables are executable paths.'

dsh-deps:
	@"$(PYTHON)" -c 'import sys; assert sys.version_info >= (3, 10), "Python 3.10+ is required"; print("Python", sys.version.split()[0])'
	@"$(NODE)" -e 'if (Number(process.versions.node.split(".")[0]) < 18) { throw new Error("Node.js 18+ is required") } console.log("Node.js", process.versions.node)'
	@$(NPM) --version

dsh-check: dsh-deps
	"$(NODE)" --check "$(PLUGIN)/index.js"
	"$(NODE)" --check "$(PLUGIN)/client.cjs"
	"$(NODE)" --check "$(PLUGIN)/server/dashboard/app.js"
	"$(PYTHON)" "$(PLUGIN)/scripts/check_versions.py"
	"$(PYTHON)" "$(PLUGIN)/server/kda_mcp.py" --probe

dsh-test:
	"$(PYTHON)" -m unittest discover -s "$(PLUGIN)/tests" -v

dsh-pack: dsh-check dsh-test
	@mkdir -p "$(DIST_DIR)"
	@dist=$$(cd "$(DIST_DIR)" && pwd) && \
	  cd "$(PLUGIN)" && $(NPM) pack --pack-destination "$$dist"

dsh-install: dsh-pack
	@archive=$$("$(PYTHON)" -c 'import json; from pathlib import Path; p = json.loads(Path("$(PLUGIN)/package.json").read_text()); print(p["name"] + "-" + p["version"] + ".tgz")') && \
	  dist=$$(cd "$(DIST_DIR)" && pwd) && \
	  $(DSH) plugin --profile "$(DSH_PROFILE)" add "$$dist/$$archive"

dsh-list:
	$(DSH) plugin --profile "$(DSH_PROFILE)" list

dsh-discover:
	"$(PYTHON)" "$(PLUGIN)/server/kda_cli.py" --pretty discover $(if $(BACKEND),--backend "$(BACKEND)")

dsh-configure:
	"$(PYTHON)" "$(PLUGIN)/server/kda_cli.py" --pretty configure --distribution "$(DISTRIBUTION)" $(if $(ENVIRONMENT),--environment "$(ENVIRONMENT)",--discover $(if $(BACKEND),--backend "$(BACKEND)"))

dsh-doctor:
	"$(PYTHON)" "$(PLUGIN)/server/kda_cli.py" --pretty doctor
