resource "aws_launch_template" "workers" {
  name_prefix = "${var.project_name}-eks-workers-"

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  block_device_mappings {
    device_name = "/dev/xvda"

    ebs {
      volume_size           = var.disk_size
      volume_type           = "gp3"
      encrypted             = true
      delete_on_termination = true
    }
  }

  tag_specifications {
    resource_type = "instance"

    tags = merge(var.tags, {
      Name = "${var.project_name}-eks-worker"
    })
  }

  tag_specifications {
    resource_type = "volume"

    tags = var.tags
  }

  tag_specifications {
    resource_type = "network-interface"

    tags = var.tags
  }

  tags = var.tags
}

resource "aws_eks_node_group" "workers" {
  cluster_name    = aws_eks_cluster.this.name
  node_group_name = "${var.project_name}-workers"
  node_role_arn   = var.eks_node_role_arn
  subnet_ids      = var.private_subnet_ids

  version        = aws_eks_cluster.this.version
  ami_type       = "AL2023_x86_64_STANDARD"
  capacity_type  = var.capacity_type
  instance_types = var.instance_types

  scaling_config {
    desired_size = var.desired_size
    min_size     = var.min_size
    max_size     = var.max_size
  }

  launch_template {
    id      = aws_launch_template.workers.id
    version = aws_launch_template.workers.latest_version
  }

  update_config {
    max_unavailable = 1
  }
  lifecycle {
    precondition {
      condition = (
        var.min_size <= var.desired_size &&
        var.desired_size <= var.max_size
      )

      error_message = "Desired size must be between minimum and maximum size."
    }
  }

  depends_on = [
    aws_eks_addon.pod_identity_agent,
    aws_eks_addon.vpc_cni,
  ]

  tags = var.tags
}

resource "aws_autoscaling_group_tag" "workers" {
  for_each = var.tags

  autoscaling_group_name = aws_eks_node_group.workers.resources[0].autoscaling_groups[0].name

  tag {
    key                 = each.key
    value               = each.value
    propagate_at_launch = false
  }
}
