# GeoLink Background Runner

`python -m background_runner` is the process entrypoint for a trusted deployment
factory. Configure `GEOLINK_BACKGROUND_FACTORY=your_package.runtime:create_app`.
The factory must return a `BackgroundApplication` created by
`build_background_application`.

The import path is deployment configuration and is trusted code. Never place it in
task payloads or accept it from model output. SIGTERM/SIGINT requests graceful
shutdown, including a signal that arrives during application startup.

## systemd

An example unit is in `deploy/geolink-background.service`. Review and adapt its
user, installation directory, virtualenv, writable data directory, and environment
file for the target host. The service account should have no shell login and only
the filesystem/network permissions needed by its configured adapters.

Install the unit after the application and environment are provisioned:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now geolink-background
sudo systemctl status geolink-background
journalctl -u geolink-background -f
```

This repository change provides a runner and deployment template; it does not
provision a host, create service accounts, install secrets, configure PostgreSQL,
or start a production service.
