# Checklist: proxy or network service (sits between a client and other servers)

## Intake questions

- Which hosts are inspected, and which pass through untouched?
- Is the host decided by the connection target or by the `Host` header?
- What happens when a body can't be inspected (too big, unknown format): pass through (fail
  open) or block (fail closed)? Follow the brief.
- What are the timeouts for each phase (connect, waiting for a slow answer, idle stream, idle
  tunnel)?
- Which long-lived connections must work (streaming, SSE, WebSockets, CONNECT tunnels)?

## Input variants

The same data written another way. Each row is handled, or listed as a known limitation.

- Escapes (`@` for `@`) and charsets other than UTF-8; a UTF-8 BOM at the start.
- Compression (`gzip`, `br`) and chunked bodies.
- Duplicate JSON keys; `NaN`, `Infinity`, huge numbers; very deep nesting.
- Content-Type: missing, wrong (JSON labelled `text/plain`), or repeated twice.
- Content after the value (a complete JSON value followed by more text).
- Unicode look-alikes (dashes U+2010 to U+2015 and U+2212 for `-`, full-width digits).
- Percent encoding and form encoding (`email=a%40b.com`).
- Address aliases: an IP address instead of the host name, upper case, a trailing dot.

## Paths

- Inspected request (plain HTTP and MITM HTTPS).
- Tunnelled (CONNECT to a host that is not inspected).
- Passed through untouched (plain HTTP to a host that is not inspected).
- Error paths: upstream refuses or is down, upstream is slow, client disconnects, bad framing.
- Timeouts per phase: connect, response head, body idle, tunnel idle in both directions.
