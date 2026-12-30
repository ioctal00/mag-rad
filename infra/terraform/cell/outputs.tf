locals {
  stacks = merge({ (local.anchor.region) = module.anchor }, module.member)
}

output "cell_id" {
  value = var.cell_id
}

output "project_tag" {
  value = var.project_tag
}

output "vpc_id" {
  value = module.anchor.vpc_id
}

output "vpc_cidr" {
  value = module.anchor.vpc_cidr
}

# Same per-region fields as terraform/envs/*/outputs.tf, so the Ansible
# inventory builder treats a cell region exactly like a main-topology env.
output "regions" {
  value = {
    for name, stack in local.stacks : name => {
      region                                  = stack.region_code
      vpc_id                                  = stack.vpc_id
      vpc_cidr                                = stack.vpc_cidr
      load_balancer_ipv4                      = stack.load_balancer_ipv4
      coordinator_public_ip                   = stack.coordinator_public_ip
      coordinator_public_ipv6                 = stack.coordinator_public_ipv6
      coordinator_private_ip                  = stack.coordinator_private_ip
      worker_public_ips                       = stack.worker_public_ips
      worker_private_ips                      = stack.worker_private_ips
      backend_public_ips                      = stack.backend_public_ips
      global_analytics_client_public_ip       = stack.global_analytics_client_public_ip
      global_analytics_client_public_ipv6     = stack.global_analytics_client_public_ipv6
      global_analytics_client_private_ip      = stack.global_analytics_client_private_ip
      global_analytics_client_attached_to_vpc = stack.global_analytics_client_attached_to_vpc
      web_portal_public_ip                    = stack.web_portal_public_ip
      web_portal_private_ip                   = stack.web_portal_private_ip
      ssh_commands                            = stack.ssh_commands
    }
  }
}
