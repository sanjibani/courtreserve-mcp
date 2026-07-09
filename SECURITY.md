# Security policy

## Reporting a vulnerability

**Please do NOT file a public GitHub issue for security vulnerabilities.**

Email security reports to **schoudhury1991@gmail.com**.

You should receive an acknowledgment within **3 business days**.

## Supported versions

| Version | Supported |
| ------- | --------- |
| 0.1.x   | ✅ Yes (current) |
| < 0.1   | ❌ No |

## Best practices for users

- Treat `COURTRESERVE_USERNAME` and `COURTRESERVE_PASSWORD` (and any other
  credentials) as secrets — never commit them, never share them. Use a
  Restricted Access API key when you only need read access.
- Run the MCP over stdio (the default) so the credentials stay in process
  memory and never cross a network boundary.
- Audit logging emits one JSONL record per tool call. Pipe it to your
  log aggregator and alert on `is_error=true` records.
