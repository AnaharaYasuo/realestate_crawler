# Cloud Run Job for Real Estate Crawler & ML Pipeline (案A: 単一Job実行, 案C: タスクアレイ拡張対応)
resource "google_cloud_run_v2_job" "crawler_pipeline_job" {
  name     = "realestate-crawler-pipeline-${var.environment}"
  location = var.region

  depends_on = [
    google_project_service.enabled_services,
    google_sql_database_instance.mysql_instance,
    google_compute_address.proxysql_ip,
    google_compute_subnetwork.subnet,
    google_secret_manager_secret_version.db_password_version,
    google_secret_manager_secret_version.slack_bot_token_version,
    google_secret_manager_secret_version.new_relic_license_key_version,
    google_secret_manager_secret_iam_member.secret_accessor
  ]

  template {
    # 案C: Cloud Run Jobs タスクアレイ並列分散実行
    task_count  = var.crawler_task_count
    parallelism = var.crawler_parallelism

    template {
      service_account = google_service_account.crawler_runner.email
      timeout         = var.crawler_timeout
      max_retries     = 0 # タイムアウト時に全タスクを丸ごと再実行する二重課金を防ぐ (Issue #549)

      vpc_access {
        network_interfaces {
          network    = google_compute_network.vpc_network.name
          subnetwork = google_compute_subnetwork.subnet.name
        }
        egress    = "PRIVATE_RANGES_ONLY" # DB通信のみVPC経由、外部通信は直接インターネットへ (Issue #673)
      }

      containers {
        image = "python:3.11-slim"

        command = ["python", "-c", "import sys; print('Initial Cloud Run Job placeholder container'); sys.exit(0)"]

        resources {
          limits = {
            cpu    = var.crawler_cpu
            memory = var.crawler_memory
          }
        }

        # 実行環境 & ロギング設定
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
          name  = "CLOUD_RUN_JOB_TIMEOUT_SEC"
          value = trimsuffix(var.crawler_timeout, "s")
        }
        env {
          name  = "ML_NUM_THREADS"
          value = "-1"
        }
        env {
          name  = "BULK_EVAL_CONCURRENCY"
          value = "2"
        }

        # データベース接続設定 (ProxySQL 経由ポート 6033)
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
          name  = "PROXYSQL_INSTANCE_NAME"
          value = google_compute_instance.proxysql_instance.name
        }
        env {
          name  = "PROXYSQL_ZONE"
          value = google_compute_instance.proxysql_instance.zone
        }
        env {
          name  = "CLOUDSQL_INSTANCE_NAME"
          value = google_sql_database_instance.mysql_instance.name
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

        # ストレージ設定 (GCS)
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

        # Slack トークン設定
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
          name = "GEMINI_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.gemini_api_key_secret.secret_id
              version = "latest"
            }
          }
        }
        env {
          name = "GEMINI_FREE_TIER_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.gemini_free_tier_api_key_secret.secret_id
              version = "latest"
            }
          }
        }

        # Slack チャンネル設定
        env {
          name  = "SLACK_CHANNEL_ID"
          value = "C0BGJF4E737"
        }
        env {
          name  = "SLACK_DEV_CHANNEL"
          value = "C0BKBHWD26T"
        }
        env {
          name  = "SLACK_ALERT_PROPERTY_ALERT"
          value = "property_alert"
        }
        env {
          name  = "SLACK_RECOMMEND_MANSION"
          value = "C0BJ87V7BM0"
        }
        env {
          name  = "SLACK_RECOMMEND_KODATE"
          value = "C0BJ87VEV0S"
        }
        env {
          name  = "SLACK_RECOMMEND_TOCHI"
          value = "C0BJA5D1GMP"
        }
        env {
          name  = "SLACK_RECOMMEND_INVEST_APARTMENT"
          value = "C0BJBUMSYGL"
        }
        env {
          name  = "SLACK_RECOMMEND_INVEST_KODATE"
          value = "C0BJ20EMQ67"
        }

        # New Relic 監視設定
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
          value = "realestate-crawler-pipeline-${var.environment}"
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
        env {
          name  = "CRAWLER_HANG_THRESHOLD_SEC"
          value = "180"
        }

        # Playwright は --disable-dev-shm-usage フラグで /tmp を利用するため shm の個別マウント不要
      }
    }
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].template[0].containers[0].image,
      template[0].template[0].containers[0].command,
      template[0].template[0].containers[0].args
    ]
  }
}

# Cloud Run Job for DB Migration (デプロイ時の自動マイグレーション実行用)
resource "google_cloud_run_v2_job" "db_migrate_job" {
  name     = "realestate-migrate-${var.environment}"
  location = var.region

  depends_on = [
    google_project_service.enabled_services,
    google_sql_database_instance.mysql_instance,
    google_compute_subnetwork.subnet,
    google_secret_manager_secret_version.db_password_version,
    google_secret_manager_secret_iam_member.secret_accessor
  ]

  template {
    template {
      service_account = google_service_account.crawler_runner.email
      timeout         = "600s"
      max_retries     = 1

      vpc_access {
        network_interfaces {
          network    = google_compute_network.vpc_network.name
          subnetwork = google_compute_subnetwork.subnet.name
        }
        egress    = "PRIVATE_RANGES_ONLY"
      }

      containers {
        image   = "python:3.11-slim"
        command = ["python", "src/crawler/manage.py", "migrate", "--noinput"]

        resources {
          limits = {
            cpu    = "1"
            memory = "1Gi"
          }
        }

        env {
          name  = "IS_CLOUD"
          value = "true"
        }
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
          name  = "CLOUDSQL_INSTANCE_NAME"
          value = google_sql_database_instance.mysql_instance.name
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
      }
    }
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].template[0].containers[0].image
    ]
  }
}

# Cloud Run Job for Safety-Net Resource Inspection (ゾンビ課金防止 自動強制停止ジョブ)
resource "google_cloud_run_v2_job" "resource_safety_net_job" {
  name     = "realestate-safety-net-${var.environment}"
  location = var.region

  depends_on = [
    google_project_service.enabled_services,
    google_sql_database_instance.mysql_instance,
    google_compute_address.proxysql_ip,
    google_compute_subnetwork.subnet,
    google_secret_manager_secret_version.db_password_version,
    google_secret_manager_secret_version.slack_bot_token_version,
    google_secret_manager_secret_iam_member.secret_accessor
  ]

  template {
    template {
      service_account = google_service_account.crawler_runner.email
      timeout         = "300s"
      max_retries     = 1

      vpc_access {
        network_interfaces {
          network    = google_compute_network.vpc_network.name
          subnetwork = google_compute_subnetwork.subnet.name
        }
        egress    = "PRIVATE_RANGES_ONLY"
      }

      containers {
        image   = "python:3.11-slim"
        command = ["python", "-c", "import sys; print('Initial safety-net job placeholder'); sys.exit(0)"]

        resources {
          limits = {
            cpu    = "1"
            memory = "512Mi"
          }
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
          name  = "CONN_MAX_AGE"
          value = "0"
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
          name  = "STORAGE_BACKEND"
          value = "gcs"
        }
        env {
          name  = "STORAGE_BUCKET"
          value = google_storage_bucket.artifacts.name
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
          name = "GEMINI_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.gemini_api_key_secret.secret_id
              version = "latest"
            }
          }
        }
        env {
          name = "GEMINI_FREE_TIER_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.gemini_free_tier_api_key_secret.secret_id
              version = "latest"
            }
          }
        }
        env {
          name  = "SLACK_ALERT_PROPERTY_ALERT"
          value = "property_alert"
        }
        env {
          name  = "SLACK_DEV_CHANNEL"
          value = "C0BKBHWD26T"
        }
        env {
          name  = "PROXYSQL_INSTANCE_NAME"
          value = google_compute_instance.proxysql_instance.name
        }
        env {
          name  = "PROXYSQL_ZONE"
          value = google_compute_instance.proxysql_instance.zone
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].template[0].containers[0].image,
      template[0].template[0].containers[0].command,
      template[0].template[0].containers[0].args
    ]
  }
}

# Cloud Run Job for Crawler Dispatcher (ProxySQL起動 & Cloud Tasks一括投入用: 実行時間5秒〜1分)
resource "google_cloud_run_v2_job" "crawler_dispatcher_job" {
  name     = "realestate-crawler-dispatcher-${var.environment}"
  location = var.region

  depends_on = [
    google_project_service.enabled_services,
    google_sql_database_instance.mysql_instance,
    google_compute_address.proxysql_ip,
    google_compute_subnetwork.subnet,
    google_cloud_tasks_queue.crawler_tasks_queue,
    google_secret_manager_secret_version.db_password_version,
    google_secret_manager_secret_iam_member.secret_accessor
  ]

  template {
    template {
      service_account = google_service_account.crawler_runner.email
      timeout         = "300s" # 5分
      max_retries     = 1

      vpc_access {
        network_interfaces {
          network    = google_compute_network.vpc_network.name
          subnetwork = google_compute_subnetwork.subnet.name
        }
        egress    = "PRIVATE_RANGES_ONLY"
      }

      containers {
        image = "python:3.11-slim"

        resources {
          limits = {
            cpu    = "1"
            memory = "1Gi"
          }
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
          name  = "CONN_MAX_AGE"
          value = "0"
        }
        env {
          name  = "PROXYSQL_INSTANCE_NAME"
          value = google_compute_instance.proxysql_instance.name
        }
        env {
          name  = "PROXYSQL_MIG_NAME"
          value = google_compute_instance.proxysql_instance.name
        }
        env {
          name  = "CLOUDSQL_INSTANCE_NAME"
          value = google_sql_database_instance.mysql_instance.name
        }
        env {
          name  = "CLOUD_TASKS_QUEUE"
          value = google_cloud_tasks_queue.crawler_tasks_queue.name
        }
        env {
          name  = "CRAWLER_WORKER_URL"
          value = "${google_cloud_run_v2_service.crawler_worker_service.uri}/api/crawl/task"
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
              secret  = "realestate-estimation-api-key-${var.environment}"
              version = "latest"
            }
          }
        }

        # New Relic 監視・直接ログ転送設定 (Issue #2193)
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
          value = "realestate-crawler-dispatcher-${var.environment}"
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
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].template[0].containers[0].image,
      template[0].template[0].containers[0].command
    ]
  }
}

# Cloud Run Job for ML Pipeline (クロール終了後に日次1回: 集約レポート・学習・バルク推論・ProxySQL停止)
resource "google_cloud_run_v2_job" "ml_pipeline_job" {
  name     = "realestate-ml-pipeline-${var.environment}"
  location = var.region

  depends_on = [
    google_project_service.enabled_services,
    google_sql_database_instance.mysql_instance,
    google_compute_address.proxysql_ip,
    google_compute_subnetwork.subnet,
    google_secret_manager_secret_version.db_password_version,
    google_secret_manager_secret_version.slack_bot_token_version,
    google_secret_manager_secret_version.gemini_api_key_version,
    google_secret_manager_secret_version.teacher_feedback_sheet_id_version,
    google_secret_manager_secret_iam_member.secret_accessor
  ]

  template {
    template {
      service_account = google_service_account.crawler_runner.email
      timeout         = "10800s" # 3時間 (Issue #1849: 曜日ローテーション再学習＋検証＋推論＋通知をDBバックアップ時刻 23:30 UTC 前に完了)
      max_retries     = 0

      vpc_access {
        network_interfaces {
          network    = google_compute_network.vpc_network.name
          subnetwork = google_compute_subnetwork.subnet.name
        }
        egress    = "PRIVATE_RANGES_ONLY"
      }

      containers {
        image = "python:3.11-slim"
        args  = ["--force"]

        resources {
          limits = {
            cpu    = var.ml_pipeline_cpu
            memory = var.ml_pipeline_memory
          }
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
          name  = "ML_NUM_THREADS"
          value = "-1"
        }
        env {
          name  = "BULK_EVAL_CONCURRENCY"
          value = "2"
        }
        env {
          name  = "VALIDATE_DATA_SKIP_URL_CHECK"
          value = "true"
        }
        env {
          name  = "ML_PIPELINE_SKIP_TRAIN"
          value = "true"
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
          name  = "CONN_MAX_AGE"
          value = "0"
        }
        env {
          name  = "PROXYSQL_INSTANCE_NAME"
          value = google_compute_instance.proxysql_instance.name
        }
        env {
          name  = "PROXYSQL_MIG_NAME"
          value = google_compute_instance.proxysql_instance.name
        }
        env {
          name  = "PROXYSQL_ZONE"
          value = google_compute_instance.proxysql_instance.zone
        }
        env {
          name  = "CLOUDSQL_INSTANCE_NAME"
          value = google_sql_database_instance.mysql_instance.name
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

        # ストレージ設定 (GCS)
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
          name = "SLACK_BOT_TOKEN"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.slack_bot_token.secret_id
              version = "latest"
            }
          }
        }

        env {
          name = "GEMINI_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.gemini_api_key_secret.secret_id
              version = "latest"
            }
          }
        }
        env {
          name = "GEMINI_FREE_TIER_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.gemini_free_tier_api_key_secret.secret_id
              version = "latest"
            }
          }
        }
        env {
          name = "TEACHER_FEEDBACK_SHEET_ID"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.teacher_feedback_sheet_id_secret.secret_id
              version = "latest"
            }
          }
        }

        # Slack チャンネル設定 (集約レポート・お宝物件通知・診断)
        env {
          name  = "SLACK_CHANNEL_ID"
          value = "C0BGJF4E737"
        }
        env {
          name  = "SLACK_DEV_CHANNEL"
          value = "C0BKBHWD26T"
        }
        env {
          name  = "SLACK_ALERT_PROPERTY_ALERT"
          value = "property_alert"
        }
        env {
          name  = "SLACK_RECOMMEND_MANSION"
          value = "C0BJ87V7BM0"
        }
        env {
          name  = "SLACK_RECOMMEND_KODATE"
          value = "C0BJ87VEV0S"
        }
        env {
          name  = "SLACK_RECOMMEND_TOCHI"
          value = "C0BJA5D1GMP"
        }
        env {
          name  = "SLACK_RECOMMEND_INVEST_APARTMENT"
          value = "C0BJBUMSYGL"
        }
        env {
          name  = "SLACK_RECOMMEND_INVEST_KODATE"
          value = "C0BJ20EMQ67"
        }

        # New Relic 監視・直接ログ転送設定 (Issue #2193)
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
          value = "realestate-ml-pipeline-${var.environment}"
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
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].template[0].containers[0].image,
      template[0].template[0].containers[0].command
    ]
  }
}




# Cloud Run Job for Recrawl Anomalies (Issue #738)
resource "google_cloud_run_v2_job" "recrawl_anomalies_job" {
  name     = "realestate-recrawl-anomalies-${var.environment}"
  location = var.region

  depends_on = [
    google_project_service.enabled_services,
    google_sql_database_instance.mysql_instance,
    google_compute_address.proxysql_ip,
    google_compute_subnetwork.subnet,
    google_secret_manager_secret_version.db_password_version,
    google_secret_manager_secret_iam_member.secret_accessor
  ]

  template {
    template {
      service_account = google_service_account.crawler_runner.email
      timeout         = var.crawler_timeout # 通常クローラーと完全同期の5時間 (18,000s)
      max_retries     = 0

      vpc_access {
        network_interfaces {
          network    = google_compute_network.vpc_network.name
          subnetwork = google_compute_subnetwork.subnet.name
        }
        egress = "PRIVATE_RANGES_ONLY"
      }

      containers {
        image   = "python:3.11-slim"
        command = ["python", "src/crawler/scripts/maintenance/recrawl_anomalies.py"]

        resources {
          limits = {
            cpu    = var.crawler_cpu
            memory = var.recrawl_memory
          }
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
          name  = "CONN_MAX_AGE"
          value = "0"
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

        # Slack トークン設定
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
          name = "GEMINI_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.gemini_api_key_secret.secret_id
              version = "latest"
            }
          }
        }
        env {
          name = "GEMINI_FREE_TIER_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.gemini_free_tier_api_key_secret.secret_id
              version = "latest"
            }
          }
        }

        # Slack チャンネル設定
        env {
          name  = "SLACK_CHANNEL_ID"
          value = "C0BGJF4E737"
        }
        env {
          name  = "SLACK_DEV_CHANNEL"
          value = "C0BKBHWD26T"
        }

        # New Relic 監視・直接ログ転送設定 (Issue #2193)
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
          value = "realestate-recrawl-anomalies-${var.environment}"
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
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].template[0].containers[0].image,
      template[0].template[0].containers[0].command,
      template[0].template[0].containers[0].args
    ]
  }
}


# Cloud Run Job for Stage 2 Image Fetch (Cloud Sites) & Gemini Free-Tier / Batch API Pipeline (Issue #2812)
resource "google_cloud_run_v2_job" "stage2_image_batch_job" {
  name     = "realestate-stage2-image-batch-${var.environment}"
  location = var.region

  depends_on = [
    google_project_service.enabled_services,
    google_sql_database_instance.mysql_instance,
    google_compute_address.proxysql_ip,
    google_compute_subnetwork.subnet,
    google_secret_manager_secret_version.db_password_version,
    google_secret_manager_secret_iam_member.secret_accessor
  ]

  template {
    template {
      service_account = google_service_account.crawler_runner.email
      timeout         = "7200s"
      max_retries     = 0

      vpc_access {
        network_interfaces {
          network    = google_compute_network.vpc_network.name
          subnetwork = google_compute_subnetwork.subnet.name
        }
        egress = "PRIVATE_RANGES_ONLY"
      }

      containers {
        image   = "python:3.11-slim"
        command = ["python", "src/crawler/scripts/ops/run_stage2_image_batch.py", "--mode", "pipeline", "--site-scope", "cloud"]

        resources {
          limits = {
            cpu    = "1"
            memory = "2Gi"
          }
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
          name  = "CONN_MAX_AGE"
          value = "0"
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
          name = "GEMINI_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.gemini_api_key_secret.secret_id
              version = "latest"
            }
          }
        }
        env {
          name = "GEMINI_FREE_TIER_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.gemini_free_tier_api_key_secret.secret_id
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
          name  = "SLACK_DEV_CHANNEL"
          value = "C0BKBHWD26T"
        }
        env {
          name  = "PROXYSQL_INSTANCE_NAME"
          value = google_compute_instance.proxysql_instance.name
        }
        env {
          name  = "PROXYSQL_ZONE"
          value = google_compute_instance.proxysql_instance.zone
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].template[0].containers[0].image,
      template[0].template[0].containers[0].command,
      template[0].template[0].containers[0].args
    ]
  }
}


# Cloud Run Job for Daily Teacher Sheet Export (06:00 JST / 21:00 UTC)
resource "google_cloud_run_v2_job" "teacher_sheet_export_job" {
  name     = "realestate-teacher-sheet-export-${var.environment}"
  location = var.region

  depends_on = [
    google_project_service.enabled_services,
    google_sql_database_instance.mysql_instance,
    google_compute_address.proxysql_ip,
    google_compute_subnetwork.subnet,
    google_secret_manager_secret_version.db_password_version,
    google_secret_manager_secret_version.teacher_feedback_sheet_id_version,
    google_secret_manager_secret_iam_member.secret_accessor
  ]

  template {
    template {
      service_account = google_service_account.crawler_runner.email
      timeout         = "600s"
      max_retries     = 0

      vpc_access {
        network_interfaces {
          network    = google_compute_network.vpc_network.name
          subnetwork = google_compute_subnetwork.subnet.name
        }
        egress = "PRIVATE_RANGES_ONLY"
      }

      containers {
        image   = "python:3.11-slim"
        command = ["python", "src/crawler/scripts/ops/export_pickups_to_sheet.py", "--slack-limit", "40", "--site-limit", "160"]

        resources {
          limits = {
            cpu    = "1"
            memory = "1Gi"
          }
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
          name  = "CONN_MAX_AGE"
          value = "0"
        }
        env {
          name  = "PROXYSQL_INSTANCE_NAME"
          value = google_compute_instance.proxysql_instance.name
        }
        env {
          name  = "PROXYSQL_ZONE"
          value = google_compute_instance.proxysql_instance.zone
        }
        env {
          name = "TEACHER_FEEDBACK_SHEET_ID"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.teacher_feedback_sheet_id_secret.secret_id
              version = "latest"
            }
          }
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
      }
    }
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].template[0].containers[0].image,
      template[0].template[0].containers[0].command,
      template[0].template[0].containers[0].args
    ]
  }
}
