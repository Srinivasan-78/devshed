terraform {
  required_version = ">= 1.5"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }
}

provider "aws" {
  region     = var.region
  access_key = var.aws_access_key_id
  secret_key = var.aws_secret_access_key
}

# Locked to free-tier eligible values. These are NOT meant to be
# overridden by end users — the API layer only ever writes the
# allowlisted values into terraform.tfvars.json.
variable "instance_type" {
  type    = string
  default = "t3.micro"
  validation {
    condition     = var.instance_type == "t3.micro"
    error_message = "Only t3.micro is permitted (free tier)."
  }
}

variable "region" {
  type    = string
  default = "us-east-1"
  validation {
    condition     = var.region == "us-east-1"
    error_message = "Only us-east-1 is permitted (free-tier allowlist)."
  }
}

variable "aws_access_key_id" {
  type      = string
  default   = null
  sensitive = true
}

variable "aws_secret_access_key" {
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

variable "subnet_id" {
  type        = string
  default     = null
  description = "Optional VPC subnet ID for the EC2 instance."
}

data "aws_ami" "amazon_linux" {
  most_recent = true
  owners      = ["amazon"]

  filter {
    name   = "name"
    values = ["al2023-ami-2023.*-x86_64"]
  }

  filter {
    name   = "architecture"
    values = ["x86_64"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }

  filter {
    name   = "root-device-type"
    values = ["ebs"]
  }
}

resource "aws_security_group" "demo" {
  name_prefix = "mcp-demo-"
  description = "Multi-cloud portfolio demo - restricted ingress and egress"

  tags = {
    Name    = "multicloud-portfolio-demo-sg"
    Project = "multicloud-portfolio"
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_vpc_security_group_ingress_rule" "ssh" {
  count             = var.ssh_cidr != null ? 1 : 0
  security_group_id = aws_security_group.demo.id
  description       = "SSH access from restricted CIDR"
  cidr_ipv4         = var.ssh_cidr
  from_port         = 22
  to_port           = 22
  ip_protocol       = "tcp"
}

resource "aws_vpc_security_group_egress_rule" "https" {
  security_group_id = aws_security_group.demo.id
  description       = "Outbound HTTPS for OS updates and API access"
  cidr_ipv4         = "0.0.0.0/0"
  from_port         = 443
  to_port           = 443
  ip_protocol       = "tcp"
}

resource "aws_instance" "demo" {
  ami                    = data.aws_ami.amazon_linux.id
  instance_type          = var.instance_type
  subnet_id              = var.subnet_id
  vpc_security_group_ids = [aws_security_group.demo.id]

  root_block_device {
    encrypted = true
  }

  metadata_options {
    http_tokens   = "required"
    http_endpoint = "enabled"
  }

  tags = {
    Name    = "multicloud-portfolio-demo"
    Project = "multicloud-portfolio"
  }

  lifecycle {
    ignore_changes = [ami]
  }
}

output "resource_id" {
  value = aws_instance.demo.id
}

output "public_ip" {
  value = aws_instance.demo.public_ip
}

output "ssh_enabled" {
  value = var.ssh_cidr != null
}

output "status" {
  value = aws_instance.demo.instance_state
}
