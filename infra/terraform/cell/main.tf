# One isolated cell: an anchor region that owns the VPC and the GAC node, and
# member regions. A member in the anchor's Vultr region joins the anchor VPC; a
# member in another Vultr region gets its own VPC (Vultr VPCs are regional) and
# reaches the GAC over WireGuard. The whole cell lives in one state file
# outside terraform/envs, so its plan can never touch the main topology.

locals {
  defaults = {
    existing_vpc_id                       = ""
    existing_vpc_cidr                     = ""
    backend_count                         = 0
    global_analytics_client_enabled       = false
    global_analytics_client_region_code   = ""
    global_analytics_client_plan          = "vhf-1c-2gb"
    global_analytics_client_resource_type = ""
    global_analytics_client_attach_vpc    = false
    web_portal_enabled                    = false
    web_portal_plan                       = "vhf-1c-2gb"
    bare_metal_mdisk_mode                 = null
    os_id                                 = 1743
    enable_ipv6                           = true
    app_port                              = 8000
    remote_analytics_base_url             = ""
    vpc_v4_subnet                         = ""
    vpc_v4_subnet_mask                    = 24
  }
  anchor  = merge(local.defaults, var.anchor)
  members = { for name, stack in var.members : name => merge(local.defaults, stack) }

  # Members outside the anchor's Vultr region cannot join its VPC.
  geo_separated = { for name, stack in local.members : name => stack.region_code != local.anchor.region_code }
  wireguard_peer_count = sum(concat([0], [
    for name, stack in local.members : stack.worker_count + 1 if local.geo_separated[name]
  ]))
  wireguard_peer_ipv4s = flatten([
    for name, stack in local.members : concat(
      [module.member[name].coordinator_public_ip],
      module.member[name].worker_public_ips
    ) if local.geo_separated[name]
  ])
}

module "anchor" {
  source = "../modules/region"

  project_tag                           = var.project_tag
  environment                           = local.anchor.region
  region_code                           = local.anchor.region_code
  create_vpc                            = true
  vpc_v4_subnet                         = local.anchor.vpc_v4_subnet
  vpc_v4_subnet_mask                    = local.anchor.vpc_v4_subnet_mask
  wireguard_peer_count                  = local.wireguard_peer_count
  wireguard_peer_ipv4s                  = local.wireguard_peer_ipv4s
  ssh_keys                              = local.anchor.ssh_keys
  admin_ipv4_cidrs                      = local.anchor.admin_ipv4_cidrs
  web_ipv4_cidrs                        = local.anchor.web_ipv4_cidrs
  db_access_ipv4_cidrs                  = local.anchor.db_access_ipv4_cidrs
  backend_count                         = local.anchor.backend_count
  worker_count                          = local.anchor.worker_count
  compute_resource_type                 = local.anchor.compute_resource_type
  backend_plan                          = local.anchor.backend_plan
  coordinator_plan                      = local.anchor.coordinator_plan
  worker_plan                           = local.anchor.worker_plan
  global_analytics_client_enabled       = local.anchor.global_analytics_client_enabled
  global_analytics_client_region_code   = local.anchor.global_analytics_client_region_code
  global_analytics_client_plan          = local.anchor.global_analytics_client_plan
  global_analytics_client_resource_type = local.anchor.global_analytics_client_resource_type
  global_analytics_client_attach_vpc    = local.anchor.global_analytics_client_attach_vpc
  web_portal_enabled                    = local.anchor.web_portal_enabled
  web_portal_plan                       = local.anchor.web_portal_plan
  bare_metal_mdisk_mode                 = local.anchor.bare_metal_mdisk_mode
  os_id                                 = local.anchor.os_id
  enable_ipv6                           = local.anchor.enable_ipv6
  app_port                              = local.anchor.app_port
  postgres_version                      = local.anchor.postgres_version
  citus_package                         = local.anchor.citus_package
  postgres_admin_password               = var.postgres_admin_password
  app_db_name                           = local.anchor.app_db_name
  app_db_user                           = local.anchor.app_db_user
  app_db_password                       = var.app_db_password
  remote_analytics_base_url             = local.anchor.remote_analytics_base_url
  tags                                  = local.anchor.tags
}

module "member" {
  source   = "../modules/region"
  for_each = local.members

  project_tag                           = var.project_tag
  environment                           = each.key
  region_code                           = each.value.region_code
  create_vpc                            = local.geo_separated[each.key]
  existing_vpc_id                       = local.geo_separated[each.key] ? "" : module.anchor.vpc_id
  existing_vpc_cidr                     = local.geo_separated[each.key] ? "" : module.anchor.vpc_cidr
  vpc_v4_subnet                         = each.value.vpc_v4_subnet
  vpc_v4_subnet_mask                    = each.value.vpc_v4_subnet_mask
  wireguard_hub_enabled                 = local.geo_separated[each.key]
  wireguard_hub_ipv4                    = local.geo_separated[each.key] ? module.anchor.global_analytics_client_public_ip : ""
  ssh_keys                              = each.value.ssh_keys
  admin_ipv4_cidrs                      = each.value.admin_ipv4_cidrs
  web_ipv4_cidrs                        = each.value.web_ipv4_cidrs
  db_access_ipv4_cidrs                  = each.value.db_access_ipv4_cidrs
  backend_count                         = each.value.backend_count
  worker_count                          = each.value.worker_count
  compute_resource_type                 = each.value.compute_resource_type
  backend_plan                          = each.value.backend_plan
  coordinator_plan                      = each.value.coordinator_plan
  worker_plan                           = each.value.worker_plan
  global_analytics_client_enabled       = false
  global_analytics_client_region_code   = each.value.global_analytics_client_region_code
  global_analytics_client_plan          = each.value.global_analytics_client_plan
  global_analytics_client_resource_type = each.value.global_analytics_client_resource_type
  global_analytics_client_attach_vpc    = false
  web_portal_enabled                    = false
  web_portal_plan                       = each.value.web_portal_plan
  bare_metal_mdisk_mode                 = each.value.bare_metal_mdisk_mode
  os_id                                 = each.value.os_id
  enable_ipv6                           = each.value.enable_ipv6
  app_port                              = each.value.app_port
  postgres_version                      = each.value.postgres_version
  citus_package                         = each.value.citus_package
  postgres_admin_password               = var.postgres_admin_password
  app_db_name                           = each.value.app_db_name
  app_db_user                           = each.value.app_db_user
  app_db_password                       = var.app_db_password
  remote_analytics_base_url             = each.value.remote_analytics_base_url
  tags                                  = each.value.tags
}
