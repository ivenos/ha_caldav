# Security policy

## Supported versions

Only the latest release gets security fixes.

## Reporting a vulnerability

- Report it privately [on GitHub](https://github.com/ivenos/ha_caldav/security/advisories/new).
- Don't open a public issue for it.
- Include the version and the steps to reproduce it.
- You get an answer within a week.

## Verifying a release

The files attached to a release carry a build provenance signed by GitHub. The source code archives GitHub adds don't. Check a file with [GitHub CLI](https://cli.github.com/):

```sh
gh attestation verify <file> -R ivenos/ha_caldav
```

Releases up to 1.6.2 have none.
