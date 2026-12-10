terraform {
  required_version = ">= 1.6.0"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
  }

  # State is local for the MVP. For team use, switch to the Azure Storage
  # backend in backend.tf.example so state is shared and locked.
}
