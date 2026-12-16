terraform {
  required_version = ">= 1.5"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
}

provider "google" {
  project     = var.project_id
  region      = var.region
  credentials = var.gcp_service_account_json
}

variable "machine_type" {
  type    = string
  default = "e2-micro"
  validation {
    condition     = var.machine_type == "e2-micro"
    error_message = "Only e2-micro is permitted (always-free tier)."
  }
}

variable "region" {
  type    = string
  default = "us-west1"
  validation {
    condition     = contains(["us-west1", "us-central1", "us-east1"], var.region)
    error_message = "Always-free e2-micro is only free in us-west1, us-central1, or us-east1."
  }
}

variable "zone" {
  type    = string
  default = "us-west1-a"
  validation {
    condition     = can(regex("^(us-west1|us-central1|us-east1)-[a-z]$", var.zone))
    error_message = "Always-free e2-micro is only free in a us-west1, us-central1, or us-east1 zone."
  }
  validation {
    condition     = startswith(var.zone, "${var.region}-")
    error_message = "zone must belong to the selected region."
  }
}

variable "project_id" {
  type = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.project_id))
    error_message = "project_id must be a valid GCP project ID (6-30 lowercase letters, digits, or hyphens)."
  }
}

variable "gcp_service_account_json" {
  type      = string
  default   = null
  sensitive = true
}

variable "deployment_name" {
  type    = string
  default = "multicloud-portfolio-demo"
  validation {
    condition     = can(regex("^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$", var.deployment_name))
    error_message = "deployment_name must be a valid GCE instance name (1-63 lowercase letters, digits, or hyphens)."
  }
}

resource "google_compute_instance" "demo" {
  name         = var.deployment_name
  machine_type = var.machine_type
  zone         = var.zone

  boot_disk {
    initialize_params {
      image = "debian-cloud/debian-12"
      size  = 30 # free tier cap: 30GB standard persistent disk
      type  = "pd-standard"
    }
  }

  network_interface {
    network = "default"
    access_config {} # ephemeral public IP
  }

  shielded_instance_config {
    enable_secure_boot          = true
    enable_vtpm                 = true
    enable_integrity_monitoring = true
  }

  metadata = {
    enable-oslogin         = "TRUE"
    block-project-ssh-keys = "TRUE"
  }

  labels = {
    project = "multicloud-portfolio"
  }
}

output "resource_id" {
  value = google_compute_instance.demo.instance_id
}

output "public_ip" {
  value = google_compute_instance.demo.network_interface[0].access_config[0].nat_ip
}

output "status" {
  value = google_compute_instance.demo.current_status
}
