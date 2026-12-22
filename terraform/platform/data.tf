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

data "aws_iam_role" "sqs_monitoring" {
  name = "${local.project_name}-sqs-monitoring-role"
}

data "aws_iam_role" "load_balancer_controller" {
  name = "${local.project_name}-aws-load-balancer-controller-role"
}
