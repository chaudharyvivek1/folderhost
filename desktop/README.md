# Folderhost Desktop

Your machines in one window: the dashboard from two devices side by side, with a
switcher, so a file on the VPS and a file on the PC are one glance apart.

```bash
cd desktop
npm install
npm start
```

Then **Add device** — a name, the tunnel URL, and that device's token. The token
is written to `devices.json` in the app's own data directory (`0600` on POSIX)
and handed to each device's own storage, so it is never shared between them.

## What it does

- **Two panes, any two devices.** Each pane loads `<url>/studio` in its own
  `persist:` partition, so a token for the VPS is not visible to the PC's page.
- **A switcher per pane.** Changing it reloads that pane against the new device.
- **No browser tab, no address bar.** A link inside a device page opens in your
  real browser rather than replacing the shell.

## What it is not

- **Not a bundled server.** It drives folderhost instances that are already
  running; it does not start one.
- **Not a second front end.** The panes are the Studio the server serves, so
  anything added there appears here without a rebuild.
- **Not signed.** The installers are unsigned, so Windows SmartScreen and macOS
  Gatekeeper will warn on first run. Signing needs a certificate per platform.

## Build

```bash
npm run dist
```

Installers land in `desktop/release/`. The `desktop` workflow does this on every
`v*` tag and attaches the result to that GitHub release.
