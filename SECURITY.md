# Security policy

## Supported versions

| Version | Supported |
|---------|-----------|
| 0.1.x   | yes       |

Fixes go into the latest 0.1.x release. Older versions do not receive fixes.

## Reporting a vulnerability

Please report security problems privately through GitHub's private vulnerability reporting on
this repository: open the **Security** tab and choose **Report a vulnerability**. Do not open a
public issue, pull request or discussion for a security problem.

Include what you did, what happened, the seisgate version and, if possible, a minimal way to
reproduce it. Never send real credentials or tokens; use invented values in examples.

## What counts

seisgate handles provider credentials on behalf of its users, so these are in scope:

- credentials or tokens appearing in logs, error messages, exception text, the OpenAPI export
  or any response body;
- any code path that stores, caches or forwards credentials beyond the single request they
  arrived with, or sends them to a host other than the provider they belong to;
- server side request forgery: a request parameter that makes seisgate contact a host other than
  the configured provider endpoints;
- archive handling on import (for example a PEER ZIP): path traversal, files written outside the
  intended location, decompression bombs or memory exhaustion that the documented guards do not
  stop;
- uploads or request bodies that bypass the documented guards and limits;
- the container image running as root or carrying secrets.

## What does not count

- a provider's own outage, maintenance, rate limits, quotas or refusals: seisgate passes them
  through on purpose (please open a normal **Provider change** issue if a provider changed);
- the security of the providers' own websites and services: report those to the provider;
- running the API openly on the internet without your own authentication or rate limiting in
  front of it: seisgate is meant to run locally or behind your own gateway.

## What to expect

A maintainer will acknowledge the report, investigate it and keep you informed through the
private advisory. When a fix is ready it is released and the advisory is published, crediting
you unless you prefer otherwise. This is a volunteer project, so no fixed response times are
promised, but security reports come before other work.
