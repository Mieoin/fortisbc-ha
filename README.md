# FortisBC natural gas for Home Assistant

A custom integration that reads your natural gas account from FortisBC's **Account Online**
(accounts.fortisbc.com): balance, bills, payments, rates, usage per billing period, and long-term
statistics for the Energy dashboard.

Not affiliated with or endorsed by FortisBC.

## What you get

One device per account, with these sensors:

| Sensor | Unit | From |
|---|---|---|
| Balance owing | CAD | account summary (negative for a credit) |
| Last bill | CAD | account summary; attributes: billing period, bill date, GJ |
| Bill due date | date | account summary (attribute: pre-authorized withdrawal) |
| Next bill date | date | account summary |
| Last payment | CAD | account summary; attribute: payment date |
| Last billing period usage | GJ | usage history; attributes: period, days, daily average |
| Last billing period average temperature | °C | usage history |
| Meter reading | – | newest bill PDF; attributes: reading date, estimated, conversion factor (GJ per unit) |
| Basic charge | CAD/d | newest bill PDF |
| Cost of gas | CAD/GJ | newest bill PDF |
| Variable rate incl. GST | CAD/GJ | newest bill PDF: delivery + storage & transport + cost of gas, with GST and the BC clean energy levy; attributes: each part |

The variable rate is the cost of one more GJ. The Energy dashboard doesn't need it: Home Assistant
doesn't allow a price entity together with an external statistic, so costs come from the cost
statistic below.

### Energy dashboard statistics

Two external statistics are written for each account:

- `fortisbc:<account>_gas_consumption` (GJ, energy)
- `fortisbc:<account>_gas_cost` (CAD: whole bills, basic charge and taxes included)

To use them: **Settings → Dashboards → Energy → Gas consumption → Add gas source**, choose
*FortisBC gas consumption*, then *Use an entity tracking the total costs* and choose *FortisBC gas cost*.

**Hand-read meters are read about once a month.** FortisBC reports how much gas each billing
period used and what each bill came to, nothing finer. The integration spreads each period's GJ and
each bill's total **evenly over the period's hours** (local time). Days and hours in the dashboard
are therefore averages, months are close, and the current, unbilled period appears only after its
bill. FortisBC is replacing meters with advanced (AMI) meters; once Account Online shows daily or
hourly readings, they can be recorded as they are instead (the spreading step is kept separate for that).

## Installation

**Marketplace** (built into Home Assistant 2026.11 and later; HACS on older versions): **Settings →
Marketplace**, search for *FortisBC*, install it, and restart Home Assistant. If your Marketplace
doesn't list it yet, add this repository by its link (type *Integration*) and install it from there.

**By hand:** copy `custom_components/fortisbc` into your Home Assistant `config/custom_components/`
folder and restart.

Then **Settings → Devices & services → Add integration → FortisBC**, and sign in with your Account
Online username and password. If the login holds several natural gas accounts, choose one; add the
others the same way.

Requires Home Assistant 2026.10 or newer.

## How it works

- Account Online signs in through SAML 2.0 and CA SiteMinder. The integration does the same with
  plain HTTP requests (no browser), keeps its cookies, and only sends the password when FortisBC asks
  for it.
- It checks the account summary every **12 hours**. Usage history, bill & payment history and new bill
  PDFs are fetched only when the summary changes, and at least weekly. Each bill PDF is read once.
- The portal shows the last 24 months; older periods and bills are kept by the integration so the
  statistics don't lose them.
- If FortisBC asks for a verification code (it hasn't so far), the setup or re-authentication flow
  asks you for it. If FortisBC stops accepting the password, Home Assistant asks you to sign in again.

## Privacy

- Your username and password are stored in Home Assistant's config entry, like other cloud
  integrations, and are sent only to FortisBC.
- Logs never contain the password, the account number, names or addresses. Diagnostics redact the
  username, password and account number; the figures (amounts, dates, GJ) stay in.
- From the bill PDFs, only amounts, dates, rates and meter readings are read: not the name, address,
  meter number or point-of-delivery number.

## Limitations

- Natural gas accounts only (not FortisBC electricity).
- Tested against one residential account with pre-authorized payments. The verification-code step and
  switching between several accounts on one login follow the portal's pages but have not been seen
  with a real account; please open an issue with a diagnostics file if they misbehave.
- Bill details come from the PDF text. If FortisBC changes the layout, the rate and meter sensors
  become unknown, and the cost statistic uses the amount from the bill history instead.

## Development

```bash
uv venv .venv --python 3.14
uv pip install --python .venv/bin/python -r requirements-dev.txt
git config core.hooksPath .githooks          # pre-push: lint + tests at 100% coverage
.venv/bin/ruff check custom_components tests
.venv/bin/mypy custom_components/fortisbc
.venv/bin/pytest tests/ --cov=custom_components/fortisbc
```

Test fixtures copy the structure of FortisBC's pages with made-up figures; there are no real names,
addresses, or account, meter or point-of-delivery numbers in this repository.

## License

MIT, see [LICENSE](LICENSE). The icon (`assets/icon.svg`, rendered to `custom_components/fortisbc/brand/`)
is original artwork: a generic gas flame, not FortisBC's logo.
