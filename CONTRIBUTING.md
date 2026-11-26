# Contributing

Thank you for helping. Issues and pull requests are welcome.

## Ground rules

- **Keep the suite green, honestly.** Run `python -m unittest discover -s tests -t .` before opening a pull request.
  Never weaken or delete a check, a test or an assertion to make something pass. If a check is wrong, explain why in
  the pull request and add a test that shows it.
- **Every new check needs a test that makes it fail.** The end-to-end tests inject faults into the synthetic server.
  Add a fault if you need one.
- **No real data.** Never commit real company data, personal data, captured pages from a real service, credentials,
  session files or exports. Tests use the synthetic register only. Domains must be reserved (`example.com`,
  `example.org`, `example.net`, `.test`, `.invalid`); a test enforces this.
- **Polite by design.** Don't add features that hide or rotate the client's identity, bypass rate limits or
  verification pages, solve CAPTCHAs, or lower the pacing floor for remote hosts. Pull requests that do will be closed.
- **Providers for real services** belong in their own repositories, maintained by people who have confirmed the
  service's terms permit that use. This repository contains only the framework and the synthetic demo provider.
- **Standard library only** at runtime. Python 3.10+.
- **Licence.** The project is licensed under the Apache License 2.0. By submitting a contribution you agree that it is
  licensed under the same terms (section 5 of the licence).

## Style

Small, readable functions; docstrings that say why. Messages for users are plain English and say what to do next.

## Conduct

Be respectful and constructive. Harassment or abuse of any kind is not tolerated.
