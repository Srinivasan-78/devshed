terraform {
  required_version = ">= 1.5"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 5.16"
    }
  }
}

provider "azurerm" {
  features {}
}

# Stub module: Azure provisioning is not yet enabled in the API allowlist.
variable "vm_size" {
  type    = string
  default = "Standard_B1s"
  validation {
    condition     = var.vm_size == "Standard_B1s"
    error_message = "Only Standard_B1s is permitted (free-tier allowlist)."
  }
}

variable "location" {
  type    = string
  default = "eastus"
}
