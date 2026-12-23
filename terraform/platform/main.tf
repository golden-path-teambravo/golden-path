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
  squad_principal_arns = var.squad_principal_arns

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

# Transfer ECR ownership to the Foundation state without destroying it.
removed {
  from = module.ecr

  lifecycle {
    destroy = false
  }
}

module "worker" {
  source = "../modules/worker"

  name            = "${local.project_name}-hello-worker"
  cluster_name    = module.eks.cluster_name
  namespace       = "links-dev"
  service_account = "hello-worker-service"
  role_arn        = data.aws_iam_role.worker.arn

  tags = merge(local.common_tags, {
    service = "hello-worker"
  })
}

# Link the AWS Load Balancer Controller service account to its IAM role
# (TEAMBRAVO-83). The controller itself is installed by
# scripts/bootstrap-platform.sh.
resource "aws_eks_pod_identity_association" "load_balancer_controller" {
  cluster_name    = module.eks.cluster_name
  namespace       = "aws-load-balancer-controller"
  service_account = "aws-load-balancer-controller"
  role_arn        = data.aws_iam_role.load_balancer_controller.arn

  tags = merge(local.common_tags, {
    service = "aws-load-balancer-controller"
  })
}

# ExternalDNS role for its service account (TEAMBRAVO-85). Off by default:
# enable only after the foundation creates the project zone and role. The
# release itself is installed by scripts/enable-external-dns.sh.
resource "aws_eks_pod_identity_association" "external_dns" {
  count = var.enable_external_dns ? 1 : 0

  cluster_name    = module.eks.cluster_name
  namespace       = "external-dns"
  service_account = "external-dns"
  role_arn        = data.aws_iam_role.external_dns[0].arn

  tags = merge(local.common_tags, {
    service = "external-dns"
  })
}
