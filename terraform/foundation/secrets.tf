# Secret values are managed separately and must never enter Terraform state.

resource "aws_secretsmanager_secret" "slack_webhooks" {
  name                    = "${local.project_name}/monitoring/slack-webhooks"
  description             = "Slack webhook credentials for platform Alertmanager"
  recovery_window_in_days = 30

  lifecycle {
    prevent_destroy = true
  }

  tags = {
    team        = "platform"
    service     = "monitoring"
    environment = "shared"
    cost-centre = "platform"
  }
}
