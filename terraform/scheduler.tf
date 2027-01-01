# Cloud Scheduler Job to trigger Daily Pipeline via Cloud Workflows
resource "google_cloud_scheduler_job" "crawler_daily_trigger" {
  name             = "realestate-crawler-daily-${var.environment}"
  description      = "Triggers real estate daily pipeline orchestration (ProxySQL -> Crawl -> ML -> Recommendation -> Stop) via Cloud Workflows"
  schedule         = var.schedule_cron
  time_zone        = "Etc/UTC"
  attempt_deadline = "300s"

  http_target {
    http_method = "POST"
    uri         = "https://workflowexecutions.googleapis.com/v1/projects/${var.project_id}/locations/${var.region}/workflows/${google_workflows_workflow.daily_pipeline_workflow.name}/executions"

    oauth_token {
      service_account_email = google_service_account.scheduler_invoker.email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }

    body = base64encode(jsonencode({
      argument = jsonencode({
        projectId        = var.project_id
        location         = var.region
        zone             = var.zone
        proxysqlInstance = google_compute_instance.proxysql_instance.name
        crawlerJob       = google_cloud_run_v2_job.crawler_pipeline_job.name
        skipPortals      = true
        skipUncrawled    = true
        skipUrlCheck     = true
      })
    }))
  }

  depends_on = [
    google_project_service.enabled_services,
    google_workflows_workflow.daily_pipeline_workflow,
    google_project_iam_member.scheduler_workflows_invoker
  ]
}

# Cloud Scheduler Job to trigger ML Pipeline once after the crawler job deadline
# Issue #1143: Decouple ML estimation & recommendations into an independent daily schedule (05:00 JST / 20:00 UTC)
resource "google_cloud_scheduler_job" "ml_pipeline_daily_trigger" {
  name             = "realestate-ml-pipeline-daily-${var.environment}"
  description      = "Triggers aggregated crawl report, ML training, bulk estimation & recommendations daily at 05:10 JST (20:10 UTC)"
  schedule         = var.ml_pipeline_schedule_cron
  time_zone        = "Etc/UTC"
  attempt_deadline = "300s"
  paused           = false

  http_target {
    http_method = "POST"
    uri         = "https://${var.region}-run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.ml_pipeline_job.name}:run"

    oauth_token {
      service_account_email = google_service_account.scheduler_invoker.email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [
    google_project_service.enabled_services,
    google_cloud_run_v2_job.ml_pipeline_job,
    google_cloud_run_v2_job_iam_member.ml_pipeline_run_invoker
  ]
}

# Cloud Scheduler Job for Stage 2 Image Fetch (Cloud Sites) & Gemini Batch API Pipeline (Issue #2812)
# Runs daily at 07:30 JST (22:30 UTC), after local 07:00 JST fetch and 05:10 JST ML pipeline
resource "google_cloud_scheduler_job" "stage2_image_batch_daily_trigger" {
  name             = "realestate-stage2-image-batch-daily-${var.environment}"
  description      = "Triggers Stage 2 cloud image fetch + Free-Tier & Gemini Batch API (50% OFF) pipeline daily at 07:30 JST (22:30 UTC)"
  schedule         = var.stage2_image_batch_schedule_cron
  time_zone        = "Etc/UTC"
  attempt_deadline = "300s"
  paused           = false

  http_target {
    http_method = "POST"
    uri         = "https://${var.region}-run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.stage2_image_batch_job.name}:run"

    oauth_token {
      service_account_email = google_service_account.scheduler_invoker.email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [
    google_project_service.enabled_services,
    google_cloud_run_v2_job.stage2_image_batch_job,
    google_cloud_run_v2_job_iam_member.stage2_image_batch_run_invoker
  ]
}

# Cloud Scheduler Job for Resource Safety-Net (Hourly 24/7)
resource "google_cloud_scheduler_job" "crawler_safety_net_trigger" {
  name             = "realestate-safety-net-daily-${var.environment}"
  description      = "Triggers safety net check hourly 24/7 to ensure ProxySQL instance/MIG & NAT are stopped when no jobs are running"
  schedule         = "0 * * * *"
  time_zone        = "Etc/UTC"
  attempt_deadline = "300s"

  http_target {
    http_method = "POST"
    uri         = "https://${var.region}-run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.resource_safety_net_job.name}:run"

    oauth_token {
      service_account_email = google_service_account.scheduler_invoker.email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [
    google_project_service.enabled_services,
    google_cloud_run_v2_job.resource_safety_net_job,
    google_cloud_run_v2_job_iam_member.safety_net_run_invoker
  ]
}

# Cloud Scheduler Job for OIDC-authenticated API Health Check (replaces unauthenticated New Relic Simple Monitor)
resource "google_cloud_scheduler_job" "estimation_api_healthcheck" {
  name             = "realestate-api-healthcheck-${var.environment}"
  description      = "OIDC-authenticated health check for IAM-protected realestate-api every 5 minutes"
  schedule         = "*/5 * * * *"
  time_zone        = "Asia/Tokyo"
  attempt_deadline = "30s"

  http_target {
    http_method = "GET"
    uri         = "${google_cloud_run_v2_service.estimation_api_service.uri}/health"

    oidc_token {
      service_account_email = google_service_account.scheduler_invoker.email
      audience              = google_cloud_run_v2_service.estimation_api_service.uri
    }
  }

  depends_on = [
    google_project_service.enabled_services,
    google_cloud_run_v2_service.estimation_api_service,
    google_cloud_run_v2_service_iam_member.estimation_api_scheduler_invoker
  ]
}



# Cloud Scheduler Job for Daily Teacher Sheet Export (06:00 JST / 21:00 UTC)
resource "google_cloud_scheduler_job" "teacher_sheet_export_daily_trigger" {
  name             = "realestate-teacher-sheet-export-daily-${var.environment}"
  description      = "Exports top 200 Stage 1 passed pickups to EstateScope_Pickup_Teacher_Loop daily at 06:00 JST (21:00 UTC)"
  schedule         = "0 21 * * *"
  time_zone        = "Etc/UTC"
  attempt_deadline = "300s"
  paused           = false

  http_target {
    http_method = "POST"
    uri         = "https://${var.region}-run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.teacher_sheet_export_job.name}:run"

    oauth_token {
      service_account_email = google_service_account.scheduler_invoker.email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [
    google_project_service.enabled_services,
    google_cloud_run_v2_job.teacher_sheet_export_job
  ]
}


# Cloud Scheduler Job for Daily Stage 2 Image Batch (07:30 JST / 22:30 UTC)
resource "google_cloud_scheduler_job" "stage2_image_batch_daily_trigger" {
  name             = "realestate-stage2-image-batch-daily-${var.environment}"
  description      = "Triggers Stage 2 cloud image fetch + Gemini Free-Tier/Batch API analysis daily at 07:30 JST (22:30 UTC)"
  schedule         = "30 22 * * *"
  time_zone        = "Etc/UTC"
  attempt_deadline = "300s"
  paused           = false

  http_target {
    http_method = "POST"
    uri         = "https://${var.region}-run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.stage2_image_batch_job.name}:run"

    oauth_token {
      service_account_email = google_service_account.scheduler_invoker.email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [
    google_project_service.enabled_services,
    google_cloud_run_v2_job.stage2_image_batch_job
  ]
}
