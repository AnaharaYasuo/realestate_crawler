# Cloud Run Service for Slack Agent & Web APIs (常時待機 / Socket Mode または Webhook)
resource "google_cloud_run_v2_service" "slack_agent_service" {
  name     = "realestate-slack-agent-${var.environment}"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_INTERNAL_ONLY" # Socket Mode (WSSアウトバウンド) のため外部インバウンド直接公開を完全遮断

  depends_on = [
    google_project_service.enabled_services,
    google_sql_database_instance.mysql_instance,
    google_compute_address.proxysql_ip,
    google_compute_subnetwork.subnet,
    google_secret_manager_secret_version.db_password_version,
    google_secret_manager_secret_version.slack_bot_token_version,
    google_secret_manager_secret_version.slack_app_token_version,
    google_secret_manager_secret_iam_member.secret_accessor
  ]

  template {
    service_account = google_service_account.crawler_runner.email

    scaling {
      min_instance_count = 0 # アイドル時0台（コスト削減）。即応性を高める場合は 1 に設定
      max_instance_count = 2
    }

    vpc_access {
      network_interfaces {
        network    = google_compute_network.vpc_network.name
        subnetwork = google_compute_subnetwork.subnet.name
      }
      egress = "PRIVATE_RANGES_ONLY" # 内部通信のみVPC経由、外部通信(Slack等)は直接インターネットへ
    }

    containers {
      image = "us-docker.pkg.dev/cloudrun/container/hello"

      resources {
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
        cpu_idle = true # リクエスト処理中のみCPU割り当て (待機中・破棄待ちのCPU課金を防止)
      }

      env {
        name  = "IS_CLOUD"
        value = "true"
      }
      env {
        name  = "LOG_FORMAT"
        value = "json"
      }
      env {
        name  = "PYTHONIOENCODING"
        value = "utf-8"
      }

      env {
        name  = "DB_HOST"
        value = google_compute_address.proxysql_ip.address
      }
      env {
        name  = "DB_NAME"
        value = var.db_name
      }
      env {
        name  = "DB_USER"
        value = var.db_user
      }
      env {
        name  = "DB_PORT"
        value = "6033"
      }
      env {
        name = "DB_PASSWORD"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.db_password_secret.secret_id
            version = "latest"
          }
        }
      }

      env {
        name = "SLACK_BOT_TOKEN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.slack_bot_token.secret_id
            version = "latest"
          }
        }
      }

      env {
        name = "SLACK_APP_TOKEN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.slack_app_token.secret_id
            version = "latest"
          }
        }
      }

      env {
        name  = "SLACK_CHANNEL_ID"
        value = "C0BGJF4E737"
      }

      env {
        name  = "SLACK_DEV_CHANNEL"
        value = "C0BKBHWD26T"
      }

      env {
        name  = "STORAGE_BACKEND"
        value = "gcs"
      }

      env {
        name  = "STORAGE_BUCKET"
        value = google_storage_bucket.artifacts.name
      }

      env {
        name  = "IMAGE_STORAGE_BUCKET"
        value = google_storage_bucket.property_images_dedicated.name
      }

      env {
        name  = "SLACK_ALLOWED_USERS"
        value = var.slack_allowed_users
      }

      env {
        name  = "SLACK_ALLOWED_BOT_IDS"
        value = var.slack_allowed_bot_ids
      }
    }
  }

  traffic {
    type    = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
    percent = 100
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].containers[0].image,
      template[0].containers[0].command
    ]
  }
}
