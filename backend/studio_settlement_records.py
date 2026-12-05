"""Shared record names and status vocabulary; no runtime or credential imports."""

PARTITION = "studio-auto-settlement"
OUTCOME_PARTITION = "studio-auto-settlement-outcome"
MANUAL_REQUEST_PARTITION = "studio-admin-settlement-request"
MANUAL_PARTITION = "studio-admin-settlement"
MANUAL_OUTCOME_PARTITION = "studio-admin-settlement-outcome"
LEDGER_STATES = ("committed", "not_written", "uncertain")
