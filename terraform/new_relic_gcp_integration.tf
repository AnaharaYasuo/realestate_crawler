# ---------------------------------------------------------
# New Relic GCP Log Streaming & Cloud Logging Integration
# Issue #473: Log in Context and centralized observability
# ---------------------------------------------------------

resource "google_pubsub_topic" "new_relic_log_topic" {
  name    = "realestate-newrelic-logs-${var.environment}"
  project = var.project_id

  labels = {
    environment = var.environment
    managed_by  = "terraform"
    purpose     = "newrelic-logging"
  }
}

resource "google_logging_project_sink" "new_relic_log_sink" {
  name                   = "realestate-newrelic-sink-${var.environment}"
  project                = var.project_id
  destination            = "pubsub.googleapis.com/${google_pubsub_topic.new_relic_log_topic.id}"
  unique_writer_identity = true

  # Stream Cloud SQL, GCE ProxySQL, and Cloud Run platform logs (requests/stderr/system).
  # Cloud Run stdout application logs are streamed directly via New Relic APM Logs in Context (Issue #2193)
  # to avoid double-ingestion while preserving infra & crash/5xx visibility.
  filter = <<-EOT
    (
      (resource.type = "cloud_run_revision" OR resource.type = "cloud_run_job")
      AND NOT logName:"run.googleapis.com%2Fstdout"
    ) OR
    resource.type = "cloudsql_database" OR
    resource.type = "gce_instance"
  EOT

  # Ensure Deploy SA can create sinks before this resource runs.
  depends_on = [google_project_iam_member.github_actions_logging_config_writer]
}

# Topic-scoped custom role (not roles/pubsub.admin) so Deploy SA can set sink
# writer_identity IAM without triggering Checkov CKV_GCP_42 / Trivy GCP-0007.
# Role bootstrap: gcloud iam roles create pubsubTopicIamManager --project=...
#   --permissions=pubsub.topics.get,pubsub.topics.getIamPolicy,pubsub.topics.setIamPolicy
resource "google_pubsub_topic_iam_member" "github_actions_newrelic_topic_iam" {
  project = var.project_id
  topic   = google_pubsub_topic.new_relic_log_topic.name
  role    = "projects/${var.project_id}/roles/pubsubTopicIamManager"
  member  = "serviceAccount:${var.github_actions_sa_email}"
}

resource "google_pubsub_topic_iam_member" "new_relic_sink_publisher" {
  project = var.project_id
  topic   = google_pubsub_topic.new_relic_log_topic.name
  role    = "roles/pubsub.publisher"
  member  = google_logging_project_sink.new_relic_log_sink.writer_identity

  depends_on = [google_pubsub_topic_iam_member.github_actions_newrelic_topic_iam]
}

# Push subscription to New Relic HTTP log intake endpoint
resource "google_pubsub_subscription" "new_relic_log_push" {
  name    = "realestate-newrelic-logs-push-${var.environment}"
  project = var.project_id
  topic   = google_pubsub_topic.new_relic_log_topic.id

  ack_deadline_seconds       = 60
  message_retention_duration = "86400s" # 1 day

  push_config {
    push_endpoint = var.new_relic_log_ingest_url != "" ? var.new_relic_log_ingest_url : "https://log-api.newrelic.com/log/v1?Api-Key=${trimspace(google_secret_manager_secret_version.new_relic_license_key_version.secret_data)}"
    attributes = {
      "x-goog-version" = "v1"
    }
    # Pub/Sub エンベロープを外してログ本文をそのまま送信する（Issue #562 #1）
    # これにより message/level/textPayload が New Relic で検索可能になる
    no_wrapper {
      write_metadata = true
    }
  }

  labels = {
    environment = var.environment
    managed_by  = "terraform"
  }
}
