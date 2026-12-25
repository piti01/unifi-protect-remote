# Security

## Reporting a vulnerability

Please do not open a public issue. Use *Security → Report a vulnerability* on GitHub. Only the latest release
receives fixes.

## What to expect from this software

**There is no login yet.** Whoever reaches the port can watch and download every recording, change settings and make
the server connect to addresses they enter. Lowering the retention deletes recordings. Therefore:

- Publish the port on localhost only and put a reverse proxy with HTTPS and authentication in front, or restrict
  access with a VPN or firewall. The proxy should also accept only your own host name.
- Never expose the port to the internet.

What is protected:

- **Passwords** are stored in plain text in `config.yaml`, readable by the service user only (mode 0600). The web
  interface never returns them, and a stored password is not sent to a changed server address.
- **The connection to the console** is encrypted, and its self-signed certificate is pinned at first contact. A
  different certificate is refused before the password is sent. `tls: skip`, or an empty
  `fingerprint` in a file written by hand, disables this check: someone between server and console could then read the
  password. Use it only in a trusted network or a VPN.
- **Other websites** cannot change settings through a visitor's browser, because changes require a JSON request.
- **Deleting on the console** does not delete backups, and backups of a console that no longer delivers don't expire.

## Hardening

- Use a separate local account on the console, only for the backup.
- Someone who takes over the console must not reach the backup server. Let the server connect to the console, and not
  the other way round, and use different passwords.
- For protection against a compromised backup server, take snapshots of the storage on the NAS.
