# Security

## Reporting a vulnerability

Do not open a public issue for a security problem. While the repository is private, email
security reports to gautam@carbonmarketshq.com. Once the repository is public, GitHub's private
vulnerability reporting is preferred: open the repository's Security tab on GitHub and choose
"Report a vulnerability".

In your report, include the version of dgz, the command you ran and what you observed.

## Scope

dgz reads files you give it and downloads the files listed in a package's `sources.yaml`. It
also calls the model API you configure and uses gdn to call the Guardian instance you configure.
Reports about any of these operations are in scope, especially cases where:

- a crafted PDF, policy bundle, archive or `sources.yaml` allows reading or writing files
  outside the package directory,
- a model or Guardian credential appears in output, logs, reports or cached responses, or
- `dgz fetch` accepts a file whose SHA-256 does not match its pin.

Vulnerabilities in Guardian, gdn, marker or Node.js are out of scope for dgz. Report them to
those projects directly.

## Supported versions

Security fixes go into the latest release.
