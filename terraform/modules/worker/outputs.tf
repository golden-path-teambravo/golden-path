output "queue_url" {
  description = "URL of the worker queue"
  value       = aws_sqs_queue.this.url
}

output "queue_arn" {
  description = "ARN of the worker queue"
  value       = aws_sqs_queue.this.arn
}