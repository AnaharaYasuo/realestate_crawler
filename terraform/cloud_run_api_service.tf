# Cloud Run Service for Web APIs & Swagger UI (価格推定推論API 外部公開用)
resource "google_cloud_run_v2_service" "estimation_api_service" {
  name     = "realestate-api-${var.environment}"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL" # 外部からのインバウンドアクセスを許可

  depends_on = [
    google_project_service.enabled_services,
    google_sql_database_instance.mysql_instance,
    google_compute_subnetwork.subnet,
    google_secret_manager_secret_version.db_password_version,
    google_secret_manager_secret_version.estimation_api_key_version,
    google_secret_manager_secret_version.new_relic_license_key_version,
    google_secret_manager_secret_iam_member.secret_accessor
  ]

  template {
    service_account = google_service_account.crawler_runner.email

    scaling {
      min_instance_count = 0 # アイドル時0台 (待機コスト¥0)
      max_instance_count = 2 # 過剰スケール防止
    }

    vpc_access {
      network_interfaces {
        network    = google_compute_network.vpc_network.name
        subnetwork = google_compute_subnetwork.subnet.name
      }
      egress    = "PRIVATE_RANGES_ONLY" # Cloud SQLへのDB通信のみVPC経由。NAT停止時も外部スクレイピング疎通可能
    }

    containers {
      image = "us-docker.pkg.dev/cloudrun/container/hello"

      resources {
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
        cpu_idle          = true # リクエスト処理中のみCPU割り当て (待機中・破棄待ちのCPU課金を防止)
        startup_cpu_boost = true
      }

      env {
        name  = "IS_CLOUD"
        value = "true"
      }
      env {
        name  = "API_PUBLIC_ONLY"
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

      # データベース接続設定: Gmailチェッカー等常時API呼び出しのため、ProxySQLではなくCloud SQLへ直接接続 (ポート3306)
      env {
        name  = "DB_HOST"
        value = google_sql_database_instance.mysql_instance.private_ip_address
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
        value = "3306"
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
        name = "ESTIMATION_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.estimation_api_key_secret.secret_id
            version = "latest"
          }
        }
      }

      env {
        name = "NEW_RELIC_LICENSE_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.new_relic_license_key.secret_id
            version = "latest"
          }
        }
      }
      env {
        name  = "NEW_RELIC_APP_NAME"
        value = "realestate-api-${var.environment}"
      }
      env {
        name  = "NEW_RELIC_DISTRIBUTED_TRACING_ENABLED"
        value = "true"
      }
      env {
        name  = "NEW_RELIC_APPLICATION_LOGGING_ENABLED"
        value = "true"
      }
      env {
        name  = "NEW_RELIC_APPLICATION_LOGGING_FORWARDING_ENABLED"
        value = "true"
      }
      env {
        name  = "NEW_RELIC_APPLICATION_LOGGING_FORWARDING_CONTEXT_DATA_ENABLED"
        value = "true"
      }
      env {
        name  = "NEW_RELIC_APPLICATION_LOGGING_METRICS_ENABLED"
        value = "true"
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

# 物件ビューワー (Next.js BFF) 専用の最小権限サービスアカウント
resource "google_service_account" "viewer_invoker" {
  account_id   = "viewer-api-invoker-${var.environment}"
  display_name = "RealEstate Viewer API Invoker (${var.environment})"
  description  = "Dedicated least-privilege SA for Next.js property viewer to invoke realestate-api via Cloud Run IAM"
}

# Cloud Run IAM 認証必須化 (allUsers を廃止し、認可済みサービスアカウント/メンバーのみ呼出し許可)
resource "google_cloud_run_v2_service_iam_member" "estimation_api_invoker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.estimation_api_service.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.crawler_runner.email}"
}

resource "google_cloud_run_v2_service_iam_member" "estimation_api_viewer_invoker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.estimation_api_service.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.viewer_invoker.email}"
}

resource "google_cloud_run_v2_service_iam_member" "estimation_api_scheduler_invoker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.estimation_api_service.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.scheduler_invoker.email}"
}

resource "google_cloud_run_v2_service_iam_member" "estimation_api_additional_invokers" {
  for_each = toset(var.estimation_api_invoker_members)
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.estimation_api_service.name
  role     = "roles/run.invoker"
  member   = each.value
}
