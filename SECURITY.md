# Security

## Reporting a vulnerability

To report a vulnerability privately, open the repository's Security tab on GitHub and choose
"Report a vulnerability". Do not open a public issue for a security problem. In your report,
include the version of dgz, the command you ran and what you observed.

## Scope

dgz reads files you give it, downloads the files listed in a package's `sources.yaml`, calls the
model API you configure, and uses gdn to call the Guardian instance you configure. Reports about
any of these operations are in scope, especially cases where:

- a crafted PDF, policy bundle, archive or `sources.yaml` can read or write files outside the
  package directory,
- a model or Guardian credential appears in output, logs, reports or cached responses,
- `dgz fetch` accepts a file whose SHA-256 does not match its pin.

Report vulnerabilities in Guardian, gdn, marker or Node.js to those projects directly.

## Supported versions

Security fixes go into the latest release.
