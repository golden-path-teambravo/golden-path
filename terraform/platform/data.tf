data "aws_iam_role" "eks_cluster" {
  name = "${local.project_name}-eks-cluster-role"
}

data "aws_iam_role" "eks_node" {
  name = "${local.project_name}-eks-node-role"
}

data "aws_iam_role" "vpc_cni" {
  name = "${local.project_name}-vpc-cni-role"
}

data "aws_iam_role" "worker" {
  name = "${local.project_name}-hello-worker-role"
}