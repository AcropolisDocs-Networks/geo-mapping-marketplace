# Security

## Reporting a problem

Please report a security problem privately: on this repository open **Security**, then **Report a vulnerability** (GitHub's private
advisory form). Do not open a public issue for it. Say which version you run (`VERSION`, or the plugin's page in Claude), what you did and
what happened.

Never put a real API key, password or token in a report, an issue or a pull request. If one has been exposed, revoke it at its provider first.

## What the plugin is built to do

- **Read-only toward services.** Requests go through one HTTP client that allows public addresses only (checked at every redirect), caps
  size and time, and parses XML with entities and network access off.
- **Your keys stay yours.** A key lives in one private file in your own credential folder, is sent only to the host it is registered for,
  and is never returned by a tool or written to a map, a log, a package or this repository. `tools/secret_scan.py` runs at each release.
- **Brand packs are checked.** A logo is accepted only as a plain drawing (no scripts, handlers, links or embedded pages), and a brand name
  only as a plain short name.
- **Nothing runs from pasted text.** A request a person approves for their own network is rebuilt as an argument list, bound to its hash,
  and limited to GET and HEAD.

## Supported versions

The newest release on the `release-1.x` line gets fixes. Install the newest `.plugin` from the Releases page.
