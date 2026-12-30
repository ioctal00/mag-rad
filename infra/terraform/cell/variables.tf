variable "vultr_api_key" {
  description = "Optional Vultr API key. Leave empty to use VULTR_API_KEY."
  type        = string
  sensitive   = true
  default     = ""
}

variable "cell_id" {
  description = "Identifier of the isolated cell. Every resource name starts with project_tag, which embeds it."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,30}$", var.cell_id))
    error_message = "cell_id must be a short lowercase identifier."
  }
}

variable "project_tag" {
  description = "Resource name prefix of this cell; it must differ from the main topology."
  type        = string

  validation {
    condition     = can(regex("^mrc-[a-z0-9-]+$", var.project_tag))
    error_message = "A cell project_tag starts with mrc- so it can never match the main master-regimes resources."
  }
}

variable "anchor" {
  description = "Rendered stack that creates the cell VPC and the GAC node."
  type        = any
}

variable "members" {
  description = "Rendered regional stacks attached to the anchor VPC, keyed by logical region."
  type        = any
  default     = {}
}

variable "postgres_admin_password" {
  type      = string
  sensitive = true
  default   = ""
}

variable "app_db_password" {
  type      = string
  sensitive = true
  default   = ""
}
