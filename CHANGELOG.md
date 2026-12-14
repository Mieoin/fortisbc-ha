# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

- Signing in through the config flow and unloading the integration no longer log Home Assistant's
  "closes the Home Assistant aiohttp session" warning: the client's session is created with
  `auto_cleanup=False` and detached instead of closed. The tests' fake session no longer hides this,
  and a new test runs the client on Home Assistant's real session.

### Changed

- README: install from the Marketplace by searching for *FortisBC* (it is in the default catalog now);
  adding the repository by its link stays as a fallback.

## [0.1.1] - 2026-12-04

### Changed

- `hacs.json` declares the country (`CA`): FortisBC serves British Columbia only, and the Marketplace
  catalog asks single-country repositories to say so. No change to the integration itself.

## [0.1.0] - 2026-12-02

### Added

- Sign-in to FortisBC Account Online over plain HTTP (SAML 2.0 / CA SiteMinder), with cookies kept
  between checks; a verification-code step and re-authentication in the config flow; a choice of
  account when a login holds several.
- Sensors: balance owing, last bill, bill due date, next bill date, last payment, last billing period
  usage (GJ) and average temperature, meter reading, basic charge, cost of gas, and the variable rate
  including GST.
- External statistics `fortisbc:<account>_gas_consumption` (GJ) and `fortisbc:<account>_gas_cost`
  (CAD), each billing period spread evenly over its hours in local time; history beyond the portal's
  24 months is kept.
- Bill PDFs are read once for line items, rates and meter readings.
- Diagnostics with the username, password and account number redacted.
- Ready for Home Assistant's Marketplace: brand icon in `brand/`, `categories` in the manifest,
  translations shipped in `translations/` only.
