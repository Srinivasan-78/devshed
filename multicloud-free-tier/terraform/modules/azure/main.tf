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

# Locked to free-tier eligible values.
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
  validation {
    condition     = contains(["eastus", "eastus2", "westus2", "centralus"], var.location)
    error_message = "Only approved free-tier Azure regions are permitted."
  }
}

variable "deployment_name" {
  type    = string
  default = "multicloud-portfolio-demo"
}

variable "admin_username" {
  type    = string
  default = "azureuser"
}

variable "ssh_public_key" {
  type      = string
  default   = null
  sensitive = true
}

variable "ssh_cidr" {
  type        = string
  default     = null
  description = "Optional restricted CIDR block allowed to SSH (port 22). Leave null to disable SSH ingress."
  validation {
    condition     = var.ssh_cidr == null ? true : (can(cidrhost(var.ssh_cidr, 0)) && var.ssh_cidr != "0.0.0.0/0")
    error_message = "ssh_cidr must be a valid IPv4 CIDR block and cannot be 0.0.0.0/0."
  }
}

resource "azurerm_resource_group" "demo" {
  name     = "${var.deployment_name}-rg"
  location = var.location

  tags = {
    Project = "multicloud-portfolio"
  }
}

resource "azurerm_virtual_network" "demo" {
  name                = "${var.deployment_name}-vnet"
  address_space       = ["10.0.0.0/16"]
  location            = azurerm_resource_group.demo.location
  resource_group_name = azurerm_resource_group.demo.name
}

resource "azurerm_subnet" "demo" {
  name                 = "${var.deployment_name}-subnet"
  resource_group_name  = azurerm_resource_group.demo.name
  virtual_network_name = azurerm_virtual_network.demo.name
  address_prefixes     = ["10.0.1.0/24"]
}

resource "azurerm_public_ip" "demo" {
  name                = "${var.deployment_name}-pip"
  location            = azurerm_resource_group.demo.location
  resource_group_name = azurerm_resource_group.demo.name
  allocation_method   = "Static"
  sku                 = "Standard"
}

resource "azurerm_network_security_group" "demo" {
  name                = "${var.deployment_name}-nsg"
  location            = azurerm_resource_group.demo.location
  resource_group_name = azurerm_resource_group.demo.name

  dynamic "security_rule" {
    for_each = var.ssh_cidr != null ? [var.ssh_cidr] : []
    content {
      name                       = "AllowSSHRestricted"
      priority                   = 100
      direction                  = "Inbound"
      access                     = "Allow"
      protocol                   = "Tcp"
      source_port_range          = "*"
      destination_port_range     = "22"
      source_address_prefix      = security_rule.value
      destination_address_prefix = "*"
    }
  }

  security_rule {
    name                       = "DenyAllInbound"
    priority                   = 4096
    direction                  = "Inbound"
    access                     = "Deny"
    protocol                   = "*"
    source_port_range          = "*"
    destination_port_range     = "*"
    source_address_prefix      = "*"
    destination_address_prefix = "*"
  }

  tags = {
    Project = "multicloud-portfolio"
  }
}

resource "azurerm_network_interface" "demo" {
  name                = "${var.deployment_name}-nic"
  location            = azurerm_resource_group.demo.location
  resource_group_name = azurerm_resource_group.demo.name

  ip_configuration {
    name                          = "internal"
    subnet_id                     = azurerm_subnet.demo.id
    private_ip_address_allocation = "Dynamic"
    public_ip_address_id          = azurerm_public_ip.demo.id
  }
}

resource "azurerm_network_interface_security_group_association" "demo" {
  network_interface_id      = azurerm_network_interface.demo.id
  network_security_group_id = azurerm_network_security_group.demo.id
}

resource "azurerm_linux_virtual_machine" "demo" {
  name                = var.deployment_name
  resource_group_name = azurerm_resource_group.demo.name
  location            = azurerm_resource_group.demo.location
  size                = var.vm_size
  admin_username      = var.admin_username
  network_interface_ids = [
    azurerm_network_interface.demo.id,
  ]

  dynamic "admin_ssh_key" {
    for_each = var.ssh_public_key != null ? [var.ssh_public_key] : []
    content {
      username   = var.admin_username
      public_key = admin_ssh_key.value
    }
  }

  os_disk {
    caching              = "ReadWrite"
    storage_account_type = "Standard_LRS"
  }

  source_image_reference {
    publisher = "Canonical"
    offer     = "0001-com-ubuntu-server-jammy"
    sku       = "22_04-lts-gen2"
    version   = "latest"
  }

  tags = {
    Project = "multicloud-portfolio"
  }
}

output "resource_id" {
  value = azurerm_linux_virtual_machine.demo.id
}

output "public_ip" {
  value = azurerm_public_ip.demo.ip_address
}

output "status" {
  value = "active"
}
