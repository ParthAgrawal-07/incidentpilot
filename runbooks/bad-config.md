# A bad configuration value

Alerts: HighErrorRate
Category: config

## Symptoms
Every request that uses one setting fails, starting at a deploy or restart. Logs name the
setting, for example "fee_percent must be between 0 and 10, got -5" in payments, or a price
that cannot be read as a number in orders.

## Check
- Search the service's logs for the error text and the setting's name.
- Find where the setting is read and checked with `search_code("fee_percent")` (or the name in
  the log line) to learn its allowed range.
- Compare the deployed value with the allowed range and with the value before the change.
- If the check itself changed in a commit, see bad-deploy instead.

## Likely causes
- A typo or a unit mix-up in a deployed value (a negative fee, text where a number belongs).
- A new deploy that reset the value to a wrong default.

## Fix
Set the value back to the last good one and restart the service. Add validation at startup
so a bad value fails the deploy, not the requests.

## Verify
The errors stop on the next requests and HighErrorRate resolves.
