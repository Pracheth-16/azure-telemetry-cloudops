provider "azurerm" {
  features {}

  # azurerm 4.x requires a subscription ID for plan/apply. Leave the variable
  # unset to use the ARM_SUBSCRIPTION_ID environment variable instead, so the
  # ID never has to be committed.
  subscription_id = var.subscription_id
}
