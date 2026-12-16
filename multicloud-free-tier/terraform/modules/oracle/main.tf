terraform {
  required_version = ">= 1.5"

  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 9.15"
    }
  }
}

provider "oci" {}

# Stub module: Oracle Cloud provisioning is not yet enabled in the API allowlist.
variable "shape" {
  type    = string
  default = "VM.Standard.E2.1.Micro"
  validation {
    condition     = var.shape == "VM.Standard.E2.1.Micro"
    error_message = "Only VM.Standard.E2.1.Micro is permitted (always-free tier)."
  }
}

variable "region" {
  type    = string
  default = "us-ashburn-1"
}
