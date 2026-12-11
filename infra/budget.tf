# Azure has no spending cap, only alerts. So this is a tripwire and not a limit, and
# the teardown at the end of the project is the thing that actually stops the spend.
resource "azurerm_monitor_action_group" "budget" {
  count = length(var.budget_alert_emails) > 0 ? 1 : 0

  name                = "ag-flightdelay-budget-${var.environment}"
  resource_group_name = azurerm_resource_group.this.name
  short_name          = "fdbudget"

  dynamic "email_receiver" {
    for_each = var.budget_alert_emails
    content {
      name          = "mail${email_receiver.key}"
      email_address = email_receiver.value
    }
  }

  tags = local.tags
}

resource "azurerm_consumption_budget_resource_group" "this" {
  name              = "budget-flightdelay-${var.environment}"
  resource_group_id = azurerm_resource_group.this.id

  amount     = var.monthly_budget_usd
  time_grain = "Monthly"

  time_period {
    start_date = formatdate("YYYY-MM-01'T'00:00:00Z", timestamp())
  }

  # Half the budget is the useful one. An alert at full spend arrives after the money
  # is gone and tells nobody anything they can act on.
  notification {
    enabled        = true
    threshold      = 50
    operator       = "GreaterThan"
    threshold_type = "Actual"

    contact_emails = var.budget_alert_emails
    contact_groups = azurerm_monitor_action_group.budget[*].id
  }

  notification {
    enabled        = true
    threshold      = 100
    operator       = "GreaterThan"
    threshold_type = "Forecasted"

    contact_emails = var.budget_alert_emails
    contact_groups = azurerm_monitor_action_group.budget[*].id
  }

  lifecycle {
    # timestamp changes on every plan and the start date cannot move once set.
    ignore_changes = [time_period]
  }
}
