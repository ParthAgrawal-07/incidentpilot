# ADR-0073: Plans with monthly limits, set by hand

- **Status:** proposed
- **Date:** 2027-01-02
- **Story:** opening the site to customers

## Context
To sell anything the server has to know who may do how much. Which prices to ask and which payment
service to use are still open, and the first customers will be few enough to handle by hand.

## Decision
An account is on a **plan**: `free`, `pro` or `team`. `domain/plans.py` says what each allows: 10, 100 and
500 investigations of own incidents in a calendar month (UTC). The numbers are a first guess.

- Used ones are counted from the history in Postgres, hidden ones included. Redis is emptied now and then
  and would forget.
- The free plan brings its own Groq key. Paid plans run on the server's once
  `INCIDENTPILOT_PAID_PLANS_ON_OUR_KEY` is on. It is off: it spends money, and needs more than the free
  tier. A run's cost limit (ADR-0008) still holds.
- `python -m incidentpilot plan EMAIL pro` (`make deploy-plan`) changes a plan. The audit log keeps the
  change with the account's id, not its address.
- The role that a person's requests run as (ADR-0059) can no longer write the plan column, or any column
  but the address and the second factor. No request can change a plan, whatever a bug does.
- Nothing takes money. A payment service later calls the same function from its webhook.

## Alternatives considered
| Option | Pros | Cons | Why not |
| --- | --- | --- | --- |
| A payment service now | customers pay by themselves | needs a registered seller, prices and terms first | those come first |
| Limits by tokens | follows the cost | nobody knows what a token is | the run's budget bounds the cost |
| Plans in Cognito groups | one place for people | a change needs AWS access and a new sign-in | the history and the limits are in Postgres |

## Consequences
- Ending a plan is by hand too, also when someone stops paying.
- Plans belong to one person. A company with several people needs shared workspaces, which do not exist.
- Deleting an account and signing up again starts a new month. On the free plan that costs us nothing.
