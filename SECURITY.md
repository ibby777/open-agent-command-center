# Security policy

## Supported versions

Security fixes are made on the latest release and `main`.

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's private vulnerability
reporting: *Security* tab → *Report a vulnerability* on
https://github.com/ibby777/open-agent-command-center/security/advisories/new

Include what you found, how to reproduce it, and the impact. You will get an acknowledgement within
7 days. Please allow time for a fix before disclosing publicly.

Especially in scope: any way for an agent to perform an action without passing the guard's checks,
reuse or forge an approval, exceed a budget cap, resume after a stop without the owner, change pinned
configuration without halting, or alter the audit log undetected (beyond the limits documented in
[docs/security.md](docs/security.md)).
