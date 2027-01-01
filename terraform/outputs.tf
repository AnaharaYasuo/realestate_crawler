
output "cloud_sql_private_ip" {
  description = "Cloud SQL Private IP Address"
  value       = google_sql_database_instance.mysql_instance.private_ip_address
}

output "cloud_sql_connection_name" {
  description = "Cloud SQL Instance Connection Name"
  value       = google_sql_database_instance.mysql_instance.connection_name
}

output "gcs_artifacts_bucket" {
  description = "Cloud Storage Bucket for ML Models, RAG, Monitoring, Backups & Artifacts (Issue #2804)"
  value       = google_storage_bucket.artifacts.name
}

output "gcs_image_bucket" {
  description = "Dedicated Cloud Storage Bucket for Property Images (Issue #2804)"
  value       = google_storage_bucket.property_images_dedicated.name
}

output "artifact_registry_repo" {
  description = "Artifact Registry Docker Repository URL"
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.crawler_repo.name}"
}

output "cloud_run_job_name" {
  description = "Cloud Run Pipeline Job Name"
  value       = google_cloud_run_v2_job.crawler_pipeline_job.name
}

output "cloud_run_service_url" {
  description = "Cloud Run Slack Agent Service URL"
  value       = google_cloud_run_v2_service.slack_agent_service.uri
}

output "budget_pubsub_topic" {
  description = "Pub/Sub Topic for Budget Alerts (Slack integration)"
  value       = google_pubsub_topic.budget_alert_topic.id
}

output "proxysql_ip" {
  description = "Private IP address for ProxySQL Connection Pool"
  value       = google_compute_address.proxysql_ip.address
}

output "proxysql_ilb_ip" {
  description = "Private IP for ProxySQL Connection Pool (Backward-compatibility alias)"
  value       = google_compute_address.proxysql_ip.address
}

output "proxysql_port" {
  description = "MySQL Traffic Port for ProxySQL Connection Pool"
  value       = 6033
}

output "estimation_api_service_url" {
  description = "Cloud Run Estimation & Viewer API Service URL"
  value       = google_cloud_run_v2_service.estimation_api_service.uri
}

output "viewer_invoker_service_account_email" {
  description = "Dedicated least-privilege Service Account email for Next.js property viewer"
  value       = google_service_account.viewer_invoker.email
}


