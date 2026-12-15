module "vpc" {
  source = "../modules/vpc"

  name     = local.project_name
  vpc_cidr = "10.0.0.0/16"
  azs      = local.azs

  tags = merge(local.common_tags, {
    service = "networking"
  })
}

module "eks" {
  source = "../modules/eks"

  project_name        = local.project_name
  kubernetes_version  = var.kubernetes_version
  private_subnet_ids  = module.vpc.private_subnet_ids
  public_access_cidrs = var.public_access_cidrs

  eks_cluster_role_arn = data.aws_iam_role.eks_cluster.arn
  eks_node_role_arn    = data.aws_iam_role.eks_node.arn
  vpc_cni_role_arn     = data.aws_iam_role.vpc_cni.arn

  admin_principal_arns = var.admin_principal_arns

  instance_types = var.instance_types
  capacity_type  = "ON_DEMAND"

  desired_size = var.desired_size
  min_size     = var.min_size
  max_size     = var.max_size

  disk_size = var.disk_size

  tags = merge(local.common_tags, {
    service = "eks"
  })

  depends_on = [module.vpc]
}

# Create an individual ECR repository for each service.
module "ecr" {
  source   = "../modules/ecr"
  for_each = local.ecr_repositories

  name         = "${local.project_name}/${each.key}"
  force_delete = each.value.force_delete

  tags = merge(local.common_tags, {
    team        = each.value.team
    service     = each.key
    cost-centre = each.value.cost_centre
  })
}