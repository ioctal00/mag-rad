terraform {
  required_version = ">= 1.5.0"

  # The state path is supplied per cell by `master-regimes-infra cell` through
  # -backend-config, together with a per-cell TF_DATA_DIR. Running Terraform
  # here by hand has no var-file and stops on the required variables.
  backend "local" {}

  required_providers {
    vultr = {
      source  = "vultr/vultr"
      version = "~> 2.30"
    }
  }
}
