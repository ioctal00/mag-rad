SHELL := /bin/bash
.NOTPARALLEL:


UV_CACHE_DIR ?= $(CURDIR)/.uv-cache
export UV_CACHE_DIR
ANSIBLE_LOCAL_TEMP ?= /tmp/ansible-local
export ANSIBLE_LOCAL_TEMP
MASTER_REGIMES_ENV_FILE ?= $(HOME)/.config/master-regimes-infra/env
export MASTER_REGIMES_ENV_FILE
BASH_ENV ?= $(MASTER_REGIMES_ENV_FILE)

# Isolated experimental cells (configs/cells/<id>.yml, runtime in
# local/cells/<id>/). CELL=<id> switches the Citracer deploy targets to that
# cell; every main-topology lifecycle target refuses to run with it.
CELL ?=
ifneq ($(strip $(INFRA_CELL)),)
ifneq ($(strip $(INFRA_CELL)),$(strip $(CELL)))
$(error INFRA_CELL=$(INFRA_CELL) is set in the shell but CELL=$(CELL); pass only CELL=<id>)
endif
endif
INFRA_CELL := $(strip $(CELL))
export INFRA_CELL
ifneq ($(INFRA_CELL),)
BASH_ENV := $(CURDIR)/common-scripts/cell_bash_env.sh
endif
export BASH_ENV
TOPOLOGY_CHECK := $(if $(INFRA_CELL),cell-check,state-check)
TOPOLOGY_INVENTORY := $(if $(INFRA_CELL),cell-inventory,single-eu-inventory)
CELL_CLI := uv run --quiet master-regimes-infra cell
CONFIRM ?=
CELL_TUNNEL_PORT ?= 8752

TOPOLOGY ?= eu-vps-single
GENERATED_DIR ?= $(CURDIR)/generated
GENERATED_SYSTEMS_DIR ?= $(GENERATED_DIR)/systems
GENERATED_RUNS_DIR ?= $(GENERATED_DIR)/runs
GENERATED_TFPLANS_DIR ?= $(GENERATED_DIR)/terraform-plans

ifeq ($(TOPOLOGY),eu-vps-single)
TOPOLOGY_SYSTEM ?= configs/systems/eu-vps-single.yml
TOPOLOGY_OUT ?= $(GENERATED_SYSTEMS_DIR)/eu-vps-single
else ifeq ($(TOPOLOGY),eu-us-gac-vps)
TOPOLOGY_SYSTEM ?= configs/systems/eu-us-gac-vps.yml
TOPOLOGY_OUT ?= $(GENERATED_SYSTEMS_DIR)/eu-us-gac-vps
else ifeq ($(TOPOLOGY),eu-us-apac-gac-vps)
TOPOLOGY_SYSTEM ?= configs/systems/eu-us-apac-gac-vps.yml
TOPOLOGY_OUT ?= $(GENERATED_SYSTEMS_DIR)/eu-us-apac-gac-vps
else
$(error Unknown TOPOLOGY=$(TOPOLOGY). Supported: eu-vps-single, eu-us-gac-vps, eu-us-apac-gac-vps)
endif

SYSTEM ?= $(TOPOLOGY_SYSTEM)
OUT ?= $(TOPOLOGY_OUT)
SINGLE_EU_SYSTEM ?= $(TOPOLOGY_SYSTEM)
SINGLE_EU_OUT ?= $(TOPOLOGY_OUT)
SINGLE_EU_TF_DIR ?= terraform/envs/eu
SINGLE_EU_PLAN_FILE ?= $(GENERATED_TFPLANS_DIR)/eu/single-eu.tfplan
SINGLE_EU_PLAN_TEXT ?= $(GENERATED_TFPLANS_DIR)/eu/single-eu.plan.txt
SINGLE_EU_DESTROY_PLAN_FILE ?= $(GENERATED_TFPLANS_DIR)/eu/single-eu-destroy.tfplan
SINGLE_EU_DESTROY_PLAN_TEXT ?= $(GENERATED_TFPLANS_DIR)/eu/single-eu-destroy.plan.txt
SINGLE_EU_ANSIBLE_LIMIT ?= eu
SINGLE_EU_PING_LIMIT ?= $(SINGLE_EU_ANSIBLE_LIMIT)
SINGLE_EU_REINSTALL_LIMIT ?= $(SINGLE_EU_ANSIBLE_LIMIT)
SINGLE_EU_VERIFY_LIMIT ?= $(SINGLE_EU_ANSIBLE_LIMIT)
RUN_LABEL ?= single-eu
CITRACER_SOURCE_DIR ?= $(CURDIR)/../citracer
CITRACER_AGENT_SOURCE_ARCHIVE ?= $(GENERATED_DIR)/citracer-agent-src.tar.gz
CITRACER_CONTROLLER_SOURCE_ARCHIVE ?= $(GENERATED_DIR)/citracer-controller-src.tar.gz
CITRACER_PG_INSTALL_MODE ?= source
CITRACER_PG_SERVER_DEV_VERSION ?=
CITRACER_PG_SOURCE_ARCHIVE ?= $(GENERATED_DIR)/citracer-pg-src.tar.gz
CITRACER_PG_PREBUILT_ARCHIVE ?=

EU_VPS_SINGLE_ARGS := TOPOLOGY=eu-vps-single SINGLE_EU_SYSTEM=configs/systems/eu-vps-single.yml SINGLE_EU_OUT=$(GENERATED_SYSTEMS_DIR)/eu-vps-single RUN_LABEL=eu-vps-single
EU_US_GAC_VPS_ARGS := TOPOLOGY=eu-us-gac-vps SINGLE_EU_SYSTEM=configs/systems/eu-us-gac-vps.yml SINGLE_EU_OUT=$(GENERATED_SYSTEMS_DIR)/eu-us-gac-vps RUN_LABEL=eu-us-gac-vps SINGLE_EU_ANSIBLE_LIMIT=db_nodes:analytics_clients:web_portals SINGLE_EU_PING_LIMIT=db_nodes:analytics_clients:web_portals SINGLE_EU_REINSTALL_LIMIT=db_nodes SINGLE_EU_VERIFY_LIMIT=db_nodes:analytics_clients SINGLE_EU_COORDINATOR_LIMIT=coordinators SINGLE_EU_DB_LIMIT=db_nodes SINGLE_EU_TOOL_LIMIT=db_nodes:analytics_clients SINGLE_EU_EXPLAIN_LIMIT=coordinators
EU_US_APAC_GAC_VPS_ARGS := TOPOLOGY=eu-us-apac-gac-vps SINGLE_EU_SYSTEM=configs/systems/eu-us-apac-gac-vps.yml SINGLE_EU_OUT=$(GENERATED_SYSTEMS_DIR)/eu-us-apac-gac-vps RUN_LABEL=eu-us-apac-gac-vps SINGLE_EU_ANSIBLE_LIMIT=db_nodes:analytics_clients SINGLE_EU_PING_LIMIT=db_nodes:analytics_clients SINGLE_EU_REINSTALL_LIMIT=db_nodes SINGLE_EU_VERIFY_LIMIT=db_nodes:analytics_clients SINGLE_EU_COORDINATOR_LIMIT=coordinators SINGLE_EU_DB_LIMIT=db_nodes SINGLE_EU_TOOL_LIMIT=db_nodes:analytics_clients SINGLE_EU_EXPLAIN_LIMIT=coordinators


.DEFAULT_GOAL := help
.PHONY: ansible-deps cell-apply cell-check cell-destroy cell-destroy-plan cell-install cell-inventory cell-list cell-ping cell-plan cell-render cell-require cell-status cell-tunnel cell-up cell-validate cell-verify cell-wireguard cell-wait state-check state-init-fresh citracer-agent-deploy citracer-agent-source-update citracer-controller-deploy citracer-controller-source-update citracer-pg-deploy citracer-pg-gac-deploy citracer-stack-deploy config-render config-validate configure-env configure-env-check doctor eu-us-apac-gac-vps-apac-down eu-us-apac-gac-vps-extend eu-us-apac-gac-vps-ping eu-us-gac-vps-ansible eu-us-gac-vps-apply eu-us-gac-vps-down eu-us-gac-vps-ping eu-us-gac-vps-plan eu-us-gac-vps-up eu-vps-single-ansible eu-vps-single-apply eu-vps-single-down eu-vps-single-plan eu-vps-single-up render single-eu-ansible single-eu-doctor single-eu-down single-eu-drift-check single-eu-install single-eu-inventory single-eu-manifest single-eu-ping single-eu-postgres-reinstall single-eu-render single-eu-tf-apply single-eu-tf-destroy single-eu-tf-destroy-plan single-eu-tf-init single-eu-tf-output single-eu-tf-plan single-eu-tf-show-destroy-plan single-eu-tf-show-plan single-eu-up single-eu-validate single-eu-verify single-eu-wait-cloud-init single-eu-wait-ssh test topology-list validate help
state-check:
	@if [[ -n "$(INFRA_CELL)" ]]; then echo "This target operates the main topology; it does not accept CELL=$(INFRA_CELL). Use the cell-* targets." >&2; exit 2; fi
	python3 common-scripts/state_ownership.py check

state-init-fresh:
	@if [[ -n "$(INFRA_CELL)" ]]; then echo "Isolated cells manage their own state under local/cells/<id>/." >&2; exit 2; fi
	python3 common-scripts/state_ownership.py init-fresh

cell-require:
	@if [[ -z "$(INFRA_CELL)" ]]; then echo "Set CELL=<cell-id>; see make cell-list" >&2; exit 2; fi
cell-list:
	@$(CELL_CLI) list
cell-validate: cell-require
	$(CELL_CLI) validate $(INFRA_CELL)
cell-render: cell-require
	$(CELL_CLI) render $(INFRA_CELL)
cell-check: cell-require
	@$(CELL_CLI) check $(INFRA_CELL)
cell-plan: cell-require
	$(CELL_CLI) plan $(INFRA_CELL) $(if $(SCALE_DOWN),--scale-down,)
cell-apply: cell-require
	$(CELL_CLI) apply $(INFRA_CELL) --confirm "$(CONFIRM)"
	$(CELL_CLI) wait $(INFRA_CELL)
cell-inventory: cell-require
	$(CELL_CLI) inventory $(INFRA_CELL)
cell-wait: cell-require cell-inventory
	$(CELL_CLI) wait $(INFRA_CELL)
cell-ping: cell-check cell-inventory
	common-scripts/run_ansible.sh ansible all -m ping
cell-install: cell-check cell-inventory ansible-deps
	common-scripts/run_ansible.sh ansible-playbook playbooks/cell-wireguard.yml
	common-scripts/run_ansible.sh ansible-playbook playbooks/site.yml
	common-scripts/run_ansible.sh ansible-playbook playbooks/verify-citus.yml
cell-wireguard: cell-check cell-inventory
	common-scripts/run_ansible.sh ansible-playbook playbooks/cell-wireguard.yml
cell-verify: cell-check cell-inventory
	common-scripts/run_ansible.sh ansible-playbook playbooks/verify-citus.yml
cell-up: cell-require
	$(MAKE) cell-apply CELL=$(INFRA_CELL) CONFIRM="$(CONFIRM)"
	$(MAKE) cell-install CELL=$(INFRA_CELL)
	$(MAKE) citracer-stack-deploy CELL=$(INFRA_CELL)
cell-status: cell-require
	@$(CELL_CLI) status $(INFRA_CELL)
cell-destroy-plan: cell-require
	$(CELL_CLI) destroy-plan $(INFRA_CELL)
cell-destroy: cell-require
	$(CELL_CLI) destroy $(INFRA_CELL) --confirm "$(CONFIRM)"
cell-tunnel: cell-require
	$(CELL_CLI) tunnel $(INFRA_CELL) --port $(CELL_TUNNEL_PORT)

help:
	@echo "Citracer infra: topology-list, config-validate, test; lifecycle and deploy targets require local state ownership."
	@echo "Isolated cells: cell-list; cell-validate|render|plan|apply|install|status|destroy-plan|destroy CELL=<id> (configs/cells/README.md)."

validate:
	uv run master-regimes-infra validate-config --system $(SYSTEM)
render: configure-env-check
	uv run master-regimes-infra render-config --system $(SYSTEM) --out $(OUT)
topology-list:
	@echo "Supported topologies:"
	@echo "  eu-vps-single   -> configs/systems/eu-vps-single.yml"
	@echo "  eu-us-gac-vps   -> configs/systems/eu-us-gac-vps.yml"
	@echo "  eu-us-apac-gac-vps -> configs/systems/eu-us-apac-gac-vps.yml"
	@echo "Isolated cells (make cell-list; configs/cells/README.md):"
	@for f in configs/cells/*.yml; do echo "  $$(basename "$$f" .yml) -> $$f"; done
config-validate: validate
config-render: render
test:
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest
configure-env:
	common-scripts/configure_env.sh
configure-env-check:
	common-scripts/configure_env.sh --only-missing
doctor: single-eu-doctor
ansible-deps:
	common-scripts/run_ansible.sh ansible-galaxy collection install -r requirements.yml
eu-vps-single-up: state-check
	$(MAKE) single-eu-up $(EU_VPS_SINGLE_ARGS)
eu-vps-single-down: state-check
	$(MAKE) single-eu-down $(EU_VPS_SINGLE_ARGS)
eu-vps-single-plan: state-check
	$(MAKE) single-eu-doctor single-eu-install single-eu-drift-check single-eu-tf-init single-eu-tf-plan single-eu-tf-show-plan $(EU_VPS_SINGLE_ARGS)
eu-vps-single-apply: state-check
	$(MAKE) single-eu-tf-apply single-eu-wait-cloud-init single-eu-inventory single-eu-ansible single-eu-verify single-eu-manifest $(EU_VPS_SINGLE_ARGS)
eu-vps-single-ansible: state-check
	$(MAKE) single-eu-install single-eu-drift-check single-eu-wait-cloud-init single-eu-inventory single-eu-ansible single-eu-verify single-eu-manifest $(EU_VPS_SINGLE_ARGS)
eu-us-gac-vps-up: state-check
	$(MAKE) ansible-deps
	MASTER_REGIMES_UP_CONFIRM=create-eu-us-gac-vhp-shared-vpc \
		common-scripts/up_eu_us_gac_vhp_shared_vpc.sh
eu-us-gac-vps-down: state-check
	MASTER_REGIMES_DESTROY_CONFIRM=destroy-eu-us-gac-vhp-shared-vpc \
		common-scripts/destroy_eu_us_gac_vhp_shared_vpc.sh
eu-us-gac-vps-plan: state-check
	$(MAKE) single-eu-doctor single-eu-install single-eu-drift-check single-eu-tf-init single-eu-tf-plan single-eu-tf-show-plan $(EU_US_GAC_VPS_ARGS)
eu-us-gac-vps-apply: state-check
	$(MAKE) eu-us-gac-vps-up
eu-us-gac-vps-ansible: state-check
	$(MAKE) single-eu-install single-eu-drift-check single-eu-wait-cloud-init single-eu-inventory single-eu-ansible single-eu-verify single-eu-manifest $(EU_US_GAC_VPS_ARGS)
eu-us-gac-vps-ping: state-check
	$(MAKE) single-eu-ping $(EU_US_GAC_VPS_ARGS)
eu-us-apac-gac-vps-extend: state-check configure-env-check ansible-deps
	MASTER_REGIMES_UP_CONFIRM=extend-eu-us-gac-with-apac \
		common-scripts/extend_eu_us_gac_with_apac.sh
eu-us-apac-gac-vps-apac-down: state-check configure-env-check
	MASTER_REGIMES_DESTROY_CONFIRM=destroy-apac-extension \
		common-scripts/destroy_apac_extension.sh
eu-us-apac-gac-vps-ping: state-check
	$(MAKE) single-eu-inventory $(EU_US_APAC_GAC_VPS_ARGS)
	common-scripts/run_ansible.sh ansible 'db_nodes:analytics_clients' -m ping
single-eu-doctor: configure-env-check
	common-scripts/single_eu_doctor.sh "$(SINGLE_EU_SYSTEM)" "$(SINGLE_EU_TF_DIR)"
single-eu-validate:
	uv run master-regimes-infra validate-config --system $(SINGLE_EU_SYSTEM)
single-eu-render: configure-env-check
	uv run master-regimes-infra render-config --system $(SINGLE_EU_SYSTEM) --out $(SINGLE_EU_OUT)
single-eu-install: state-check single-eu-render
	mkdir -p $(SINGLE_EU_TF_DIR) ansible/group_vars
	install -m 0600 $(SINGLE_EU_OUT)/terraform/envs/eu/terraform.tfvars $(SINGLE_EU_TF_DIR)/terraform.tfvars
	install -m 0600 $(SINGLE_EU_OUT)/ansible/group_vars/all.yml ansible/group_vars/all.yml
	terraform fmt $(SINGLE_EU_OUT)/terraform/envs/eu/terraform.tfvars $(SINGLE_EU_TF_DIR)/terraform.tfvars
single-eu-drift-check: state-check single-eu-render
	terraform fmt $(SINGLE_EU_OUT)/terraform/envs/eu/terraform.tfvars
	@if [[ ! -f "$(SINGLE_EU_TF_DIR)/terraform.tfvars" ]]; then echo "Missing $(SINGLE_EU_TF_DIR)/terraform.tfvars. Run: make single-eu-install"; exit 1; fi
	@cmp -s "$(SINGLE_EU_OUT)/terraform/envs/eu/terraform.tfvars" "$(SINGLE_EU_TF_DIR)/terraform.tfvars" || { echo "Drift: $(SINGLE_EU_TF_DIR)/terraform.tfvars differs from rendered config"; exit 1; }
	@cmp -s "$(SINGLE_EU_OUT)/ansible/group_vars/all.yml" "ansible/group_vars/all.yml" || { echo "Drift: ansible/group_vars/all.yml differs from rendered config"; exit 1; }
	@echo "OK: rendered and installed single-EU config match."
single-eu-tf-init: state-check
	terraform -chdir=$(SINGLE_EU_TF_DIR) init -input=false
single-eu-tf-plan: state-check
	mkdir -p $(dir $(SINGLE_EU_PLAN_FILE))
	terraform -chdir=$(SINGLE_EU_TF_DIR) plan -input=false -out=$(SINGLE_EU_PLAN_FILE)
	terraform -chdir=$(SINGLE_EU_TF_DIR) show -no-color $(SINGLE_EU_PLAN_FILE) > $(SINGLE_EU_PLAN_TEXT)
	@echo "Saved plan: $(SINGLE_EU_PLAN_FILE)"
	@echo "Saved readable plan: $(SINGLE_EU_PLAN_TEXT)"
single-eu-tf-show-plan: state-check
	@if [[ ! -f "$(SINGLE_EU_PLAN_FILE)" ]]; then echo "Missing $(SINGLE_EU_PLAN_FILE). Run: make single-eu-tf-plan"; exit 1; fi
	terraform -chdir=$(SINGLE_EU_TF_DIR) show -no-color $(SINGLE_EU_PLAN_FILE)
single-eu-tf-apply: state-check
	@if [[ ! -f "$(SINGLE_EU_PLAN_FILE)" ]]; then echo "Missing $(SINGLE_EU_PLAN_FILE). Run: make single-eu-tf-plan"; exit 1; fi
	terraform -chdir=$(SINGLE_EU_TF_DIR) apply -auto-approve $(SINGLE_EU_PLAN_FILE)
single-eu-tf-output: state-check
	terraform -chdir=$(SINGLE_EU_TF_DIR) output
single-eu-tf-destroy-plan: state-check
	mkdir -p $(dir $(SINGLE_EU_DESTROY_PLAN_FILE))
	terraform -chdir=$(SINGLE_EU_TF_DIR) plan -destroy -input=false -out=$(SINGLE_EU_DESTROY_PLAN_FILE)
	terraform -chdir=$(SINGLE_EU_TF_DIR) show -no-color $(SINGLE_EU_DESTROY_PLAN_FILE) > $(SINGLE_EU_DESTROY_PLAN_TEXT)
	@echo "Saved destroy plan: $(SINGLE_EU_DESTROY_PLAN_FILE)"
	@echo "Saved readable destroy plan: $(SINGLE_EU_DESTROY_PLAN_TEXT)"
single-eu-tf-show-destroy-plan: state-check
	@if [[ ! -f "$(SINGLE_EU_DESTROY_PLAN_FILE)" ]]; then echo "Missing $(SINGLE_EU_DESTROY_PLAN_FILE). Run: make single-eu-tf-destroy-plan"; exit 1; fi
	terraform -chdir=$(SINGLE_EU_TF_DIR) show -no-color $(SINGLE_EU_DESTROY_PLAN_FILE)
single-eu-tf-destroy: state-check
	@if [[ ! -f "$(SINGLE_EU_DESTROY_PLAN_FILE)" ]]; then echo "Missing $(SINGLE_EU_DESTROY_PLAN_FILE). Run: make single-eu-tf-destroy-plan"; exit 1; fi
	terraform -chdir=$(SINGLE_EU_TF_DIR) apply -auto-approve $(SINGLE_EU_DESTROY_PLAN_FILE)
single-eu-down: state-check configure-env-check single-eu-tf-init single-eu-tf-destroy-plan single-eu-tf-destroy
single-eu-wait-ssh: state-check
	@set -euo pipefail; \
	mapfile -t HOSTS < <(terraform -chdir=$(SINGLE_EU_TF_DIR) output -json ssh_commands | python3 common-scripts/terraform_ssh_hosts.py); \
	if [[ "$${#HOSTS[@]}" -eq 0 ]]; then echo "No SSH hosts found in $(SINGLE_EU_TF_DIR) outputs"; exit 1; fi; \
	common-scripts/wait_for_ssh_hosts.sh "$${HOSTS[@]}"
single-eu-wait-cloud-init: state-check single-eu-wait-ssh
	@set -euo pipefail; \
	mapfile -t HOSTS < <(terraform -chdir=$(SINGLE_EU_TF_DIR) output -json ssh_commands | python3 common-scripts/terraform_ssh_hosts.py); \
	if [[ "$${#HOSTS[@]}" -eq 0 ]]; then echo "No SSH hosts found in $(SINGLE_EU_TF_DIR) outputs"; exit 1; fi; \
	common-scripts/wait_for_cloud_init_hosts.sh "$${HOSTS[@]}"
single-eu-inventory: state-check
	mkdir -p ansible/inventory
	TF_BASE_DIR=$(CURDIR)/terraform python3 ansible/inventory/terraform_inventory.py > ansible/inventory/generated.json
single-eu-ping: state-check single-eu-wait-cloud-init single-eu-inventory
	common-scripts/run_ansible.sh ansible '$(SINGLE_EU_PING_LIMIT)' -m ping
single-eu-ansible: state-check single-eu-wait-cloud-init single-eu-inventory
	common-scripts/run_ansible.sh ansible-playbook playbooks/site.yml --limit '$(SINGLE_EU_ANSIBLE_LIMIT)'
single-eu-postgres-reinstall: state-check single-eu-install single-eu-wait-cloud-init single-eu-inventory
	common-scripts/run_ansible.sh ansible-playbook playbooks/reinstall-postgresql.yml --limit '$(SINGLE_EU_REINSTALL_LIMIT)' -e postgresql_reinstall_confirm=true
	common-scripts/run_ansible.sh ansible-playbook playbooks/site.yml --limit '$(SINGLE_EU_ANSIBLE_LIMIT)'
	common-scripts/run_ansible.sh ansible-playbook playbooks/verify-citus.yml --limit '$(SINGLE_EU_VERIFY_LIMIT)'
single-eu-verify: state-check single-eu-inventory
	common-scripts/run_ansible.sh ansible-playbook playbooks/verify-citus.yml --limit '$(SINGLE_EU_VERIFY_LIMIT)'
single-eu-manifest: state-check
	python3 common-scripts/collect_single_eu_manifest.py --system "$(SINGLE_EU_SYSTEM)" --tf-dir "$(SINGLE_EU_TF_DIR)" --out-dir "$(GENERATED_RUNS_DIR)/infra-manifests" --label "$(RUN_LABEL)"
citracer-pg-deploy: $(TOPOLOGY_CHECK) $(TOPOLOGY_INVENTORY)
ifeq ($(CITRACER_PG_INSTALL_MODE),source)
	mkdir -p "$(dir $(CITRACER_PG_SOURCE_ARCHIVE))"
	tar --exclude='*.o' --exclude='*.bc' --exclude='*.so' --exclude='.deps' \
		-C "$(CITRACER_SOURCE_DIR)/extensions/citracer_pg" -czf "$(CITRACER_PG_SOURCE_ARCHIVE)" .
	CITRACER_PG_INSTALL_MODE=source \
		CITRACER_PG_SERVER_DEV_VERSION="$(CITRACER_PG_SERVER_DEV_VERSION)" \
		CITRACER_PG_SOURCE_ARCHIVE="$(abspath $(CITRACER_PG_SOURCE_ARCHIVE))" \
		common-scripts/run_ansible.sh ansible-playbook playbooks/deploy-citracer-pg.yml \
		$(if $(CITRACER_PG_DEPLOY_LIMIT),--limit "$(CITRACER_PG_DEPLOY_LIMIT)",)
else ifeq ($(CITRACER_PG_INSTALL_MODE),prebuilt)
	@test -n "$(CITRACER_PG_PREBUILT_ARCHIVE)" || (echo "Set CITRACER_PG_PREBUILT_ARCHIVE" >&2; exit 2)
	CITRACER_PG_INSTALL_MODE=prebuilt \
		CITRACER_PG_PREBUILT_ARCHIVE="$(abspath $(CITRACER_PG_PREBUILT_ARCHIVE))" \
		common-scripts/run_ansible.sh ansible-playbook playbooks/deploy-citracer-pg.yml
else
	@echo "CITRACER_PG_INSTALL_MODE must be source or prebuilt" >&2
	@exit 2
endif
citracer-pg-gac-deploy: $(TOPOLOGY_CHECK) $(TOPOLOGY_INVENTORY)
	@test "$(CITRACER_PG_INSTALL_MODE)" = "source" || (echo "GAC-only deployment currently requires CITRACER_PG_INSTALL_MODE=source" >&2; exit 2)
	mkdir -p "$(dir $(CITRACER_PG_SOURCE_ARCHIVE))"
	tar --exclude='*.o' --exclude='*.bc' --exclude='*.so' --exclude='.deps' \
		-C "$(CITRACER_SOURCE_DIR)/extensions/citracer_pg" -czf "$(CITRACER_PG_SOURCE_ARCHIVE)" .
	CITRACER_PG_INSTALL_MODE=source \
		CITRACER_PG_SERVER_DEV_VERSION="$(CITRACER_PG_SERVER_DEV_VERSION)" \
		CITRACER_PG_SOURCE_ARCHIVE="$(abspath $(CITRACER_PG_SOURCE_ARCHIVE))" \
		common-scripts/run_ansible.sh ansible-playbook playbooks/deploy-citracer-pg.yml \
		--limit analytics_clients
citracer-agent-deploy: $(TOPOLOGY_CHECK) $(TOPOLOGY_INVENTORY)
	@test -n "$${CITRACER_AGENT_TOKEN:-}" || (echo "Set CITRACER_AGENT_TOKEN" >&2; exit 2)
	mkdir -p "$(dir $(CITRACER_AGENT_SOURCE_ARCHIVE))"
	tar --exclude='__pycache__' --exclude='*.py[co]' \
		-C "$(CITRACER_SOURCE_DIR)/src" -czf "$(CITRACER_AGENT_SOURCE_ARCHIVE)" citracer
	CITRACER_AGENT_SOURCE_ARCHIVE="$(abspath $(CITRACER_AGENT_SOURCE_ARCHIVE))" \
		common-scripts/run_ansible.sh ansible-playbook playbooks/deploy-citracer-agent.yml \
		$(if $(CITRACER_AGENT_DEPLOY_LIMIT),--limit "$(CITRACER_AGENT_DEPLOY_LIMIT)",)
citracer-agent-source-update: $(TOPOLOGY_CHECK) $(TOPOLOGY_INVENTORY)
	mkdir -p "$(dir $(CITRACER_AGENT_SOURCE_ARCHIVE))"
	tar --exclude='__pycache__' --exclude='*.py[co]' \
		-C "$(CITRACER_SOURCE_DIR)/src" -czf "$(CITRACER_AGENT_SOURCE_ARCHIVE)" citracer
	CITRACER_AGENT_SOURCE_ARCHIVE="$(abspath $(CITRACER_AGENT_SOURCE_ARCHIVE))" \
		common-scripts/run_ansible.sh ansible-playbook playbooks/update-citracer-agent-source.yml
citracer-controller-deploy: $(TOPOLOGY_CHECK) $(TOPOLOGY_INVENTORY)
	@test -n "$${CITRACER_SERVER_TOKEN:-}" || (echo "Set CITRACER_SERVER_TOKEN" >&2; exit 2)
	@test -n "$${CITRACER_AGENT_TOKEN:-}" || (echo "Set CITRACER_AGENT_TOKEN" >&2; exit 2)
	@test -n "$${MASTER_REGIMES_POSTGRES_ADMIN_PASSWORD:-}" || (echo "Set MASTER_REGIMES_POSTGRES_ADMIN_PASSWORD" >&2; exit 2)
	python3 common-scripts/package_citracer_controller.py \
		--source-root "$(CITRACER_SOURCE_DIR)" \
		--catalog "$(CITRACER_SOURCE_DIR)/examples/trace-catalog.example.json" \
		--output "$(CITRACER_CONTROLLER_SOURCE_ARCHIVE)"
	CITRACER_CONTROLLER_SOURCE_ARCHIVE="$(abspath $(CITRACER_CONTROLLER_SOURCE_ARCHIVE))" \
		common-scripts/run_ansible.sh ansible-playbook playbooks/deploy-citracer-controller.yml
citracer-controller-source-update: $(TOPOLOGY_CHECK) $(TOPOLOGY_INVENTORY)
	python3 common-scripts/package_citracer_controller.py \
		--source-root "$(CITRACER_SOURCE_DIR)" \
		--catalog "$(CITRACER_SOURCE_DIR)/examples/trace-catalog.example.json" \
		--output "$(CITRACER_CONTROLLER_SOURCE_ARCHIVE)"
	CITRACER_CONTROLLER_SOURCE_ARCHIVE="$(abspath $(CITRACER_CONTROLLER_SOURCE_ARCHIVE))" \
		common-scripts/run_ansible.sh ansible-playbook playbooks/update-citracer-controller-source.yml
citracer-stack-deploy: $(TOPOLOGY_CHECK)
	$(MAKE) citracer-pg-deploy
	CITRACER_AGENT_ENABLE_HOOK_COLLECTOR=true \
	CITRACER_AGENT_ENABLE_AUTO_EXPLAIN=false \
		$(MAKE) citracer-agent-deploy
	$(MAKE) citracer-controller-deploy
single-eu-up: state-check single-eu-doctor single-eu-install single-eu-drift-check ansible-deps single-eu-tf-init single-eu-tf-plan single-eu-tf-apply single-eu-wait-cloud-init single-eu-inventory single-eu-ansible single-eu-verify single-eu-manifest
