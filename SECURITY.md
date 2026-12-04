# Security policy

PBIRS Hub stores service account credentials, reads report permissions and decides which reports each person
can see, so security issues matter to us.

## Reporting a vulnerability

Please do **not** open a public issue. Use GitHub's private reporting instead: **Security → Report a
vulnerability** on this repository. Include the version, the steps to reproduce and the impact you expect.

We aim to acknowledge a report within 5 working days and to ship a fix or a mitigation for confirmed issues
as soon as we can. We will credit you in the release notes unless you prefer otherwise.

## Supported versions

Only the latest release gets security fixes.

## Scope notes

* `docker-compose.demo.yml` uses fixed keys and passwords on purpose. It is for local evaluation only and is
  not a vulnerability.
* With `ENV=prod` (the default) the hub refuses to start with unsafe settings, such as an empty secret key or
  LDAP without TLS. Reports about `ENV=dev` behaviour are welcome but are usually low severity.

## Hardening checklist

* Run the hub behind a TLS reverse proxy and keep `COOKIE_SECURE=true`.
* Keep `HUB_SECRET_KEY` and `.env` out of version control and back them up; settings secrets are encrypted
  with this key.
* Use read-only accounts for PBIRS, the ReportServer database and Active Directory.
* Keep "Hide logins, servers and addresses" (Settings → LLM) on if you enable an external LLM.
* Check the audit log chain from time to time: `python -m app.manage audit-verify`.
