terraform {
  required_version = ">= 1.5"

  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 10.0"
    }
  }
}

provider "oci" {}

# Locked to always-free eligible values.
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
  validation {
    condition     = contains(["us-ashburn-1", "us-phoenix-1"], var.region)
    error_message = "Only approved always-free Oracle regions are permitted."
  }
}

variable "compartment_id" {
  type = string
  validation {
    condition     = length(trimspace(var.compartment_id)) > 0
    error_message = "compartment_id must be a non-empty OCI compartment OCID."
  }
}

variable "availability_domain" {
  type = string
  validation {
    condition     = length(trimspace(var.availability_domain)) > 0
    error_message = "availability_domain must be a non-empty OCI availability domain."
  }
}

variable "subnet_id" {
  type = string
  validation {
    condition     = length(trimspace(var.subnet_id)) > 0
    error_message = "subnet_id must be a non-empty OCI subnet OCID."
  }
}

variable "image_id" {
  type = string
  validation {
    condition     = length(trimspace(var.image_id)) > 0
    error_message = "image_id must be a non-empty OCI image OCID."
  }
}

variable "deployment_name" {
  type    = string
  default = "multicloud-portfolio-demo"
}

resource "oci_core_instance" "demo" {
  availability_domain = var.availability_domain
  compartment_id      = var.compartment_id
  display_name        = var.deployment_name
  shape               = var.shape

  create_vnic_details {
    subnet_id        = var.subnet_id
    assign_public_ip = true
  }

  source_details {
    source_type = "image"
    source_id   = var.image_id
  }

  freeform_tags = {
    Project = "multicloud-portfolio"
  }
}

output "resource_id" {
  value = oci_core_instance.demo.id
}

output "public_ip" {
  value = oci_core_instance.demo.public_ip
}

output "status" {
  value = oci_core_instance.demo.state
}
