# Security policy

**Reports are private.** In this repository’s GitHub Security tab, choose **Report a vulnerability** if the option is enabled. If it is unavailable, use an established private channel to the maintainer, or ask publicly only how to reach the maintainer privately. Do not publish incident details in issues, pull requests, or Actions logs. No specific response time or supported-release window is promised.

In your private report, include the affected commit, endpoint, observable impact, and sanitized request/response status. Do not include signed media URLs, query tokens, cookies, OAuth headers, credentials, private server addresses, runner labels or full environment/log dumps. Report observations; do not probe deployments you do not own.

## Running the service

- Bind local trials to loopback. For shared deployments, use a trusted TLS reverse proxy with authentication and request/stream limits appropriate to your audience. CORS controls browser access to responses, not access by native clients. Disable trust in client-supplied forwarding headers at the edge; set `PUBLIC_BASE_URL` so that `audio_url` does not depend on request headers.
- Temporary provider URLs may authorize access until they expire. Avoid logging or saving them; report HTTP status and a local correlation ID instead. Do not paste authentication data into this service or try to defeat provider access controls.
- Run checks for untrusted contributions on an isolated hosted runner. Never run pull-request code on a runner that can control the serving machine or Docker daemon. Keep staging and serving instances separate; retain a known-good artifact and check both candidate health before switching and serving health after any rollback.
- If a secret is exposed, invalidate it with its issuer and review access through the owner’s usual incident channel. Deleting a public comment or commit does not revoke it.

[GitHub private reporting guide](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/report-privately)
