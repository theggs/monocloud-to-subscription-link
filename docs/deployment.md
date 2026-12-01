# Deployment and private configuration

This document is for the person running the service. Account operations, plan/node
selection and client import/update instructions belong to the management page's
**导入客户端**. The README Quick start covers only the first local startup.

## Docker Compose

Docker with the Compose plugin is sufficient; host Python and uv are not needed.
**Edit only these two files in the deployment root:**

| File | What you configure |
| --- | --- |
| `.env` | Management password, published address/port, data location and runtime UID/GID. |
| `config.toml` | MonoCloud OAuth credentials and v2 response keys, public URL, client/Tailscale settings and optional offline template selection. |

Compose supplies the container's internal paths and mounts. Do not edit
`compose.yaml` to enter credentials. Root `.env` and `config.toml` are ignored by
Git and excluded from the image build context.

### First startup

From the repository root, for a **new installation**:

```sh
chmod 700 .
mkdir -p templates
cp deploy/compose.env.example .env
cp deploy/config.example.toml config.toml
chmod 600 .env
chmod 644 config.toml
```

Keep the deployment directory private (`700`). The default container user is
UID/GID `10001:10001`, so the mounted TOML must be readable by that user; `644`
inside the private host directory provides that access. For the matching-owner
NAS setup below, use `600` instead. Compose reads `.env` on the host; it explicitly
passes only the management password and the explicitly supported trusted-proxy
setting into the service, rather than forwarding the entire file.

Edit `.env` and replace its password placeholder. Single quotes preserve literal
`$` characters in a password. For a password containing single quotes, use a
double-quoted value and double each literal `$`, for example
`MONOCLOUD_WEB_PASSWORD="example-$$value-'quoted"`. Do not reuse a password from
an example. Compose refuses missing or empty management
passwords. Edit `config.toml` to supply your private `monocloud.client_id`,
`client_secret`, `response_key_id` and `response_key` as required by the upstream.
Existing installations should use the migration section instead of replacing
working configuration with examples.

```sh
docker compose config --quiet
docker compose up -d --build
```

Open `http://127.0.0.1:8080/` and authenticate as `admin` using the password from
`.env`. Follow the management page from account login to **导入客户端**. Startup
does not install packages; the image contains locked production dependencies.

By default the published port listens on host loopback. For a trusted LAN, set
`BIND_ADDRESS=0.0.0.0` in `.env` and set `server.public_url` in `config.toml` to the
reachable host URL, including the published `PORT`. The internal listener remains
`0.0.0.0:8080`. For HTTPS, follow the reverse-proxy section below.

### Directory guide

```text
monocloud-to-subscription-link/
  .env                  # EDIT: deployment settings and management password
  config.toml           # EDIT: application settings and private API keys
  compose.yaml          # supplied by the project; no private settings here
  templates/            # optional official assets; empty is valid
  data/                 # program-managed state, when DATA_DIR=./data
  .deployment/          # deployer-managed version and verification records
  deploy/               # example files; copying them is a first-install step
  ...                   # project source, tests and documentation
```

Do not edit `data/token.json` or `data/subscription.json` to configure the service.
By default Compose uses the `subscription-data` named volume instead of host
`data/`; it persists the complete `/data` directory. Keep the same Compose project
name and storage location across upgrades so login sessions and subscription
credentials remain stable. Do not use `docker compose down -v` on a live deployment.

### Optional official templates

The standard Compose file already mounts host `templates/` read-only at
`/templates`. Keep the directory present even when it is empty. Normal operation
fetches templates over HTTPS. To use an offline snapshot, put only the verified
`update.json` and `Clash_ss` files there and enable `template_dir = "/templates"`
in `config.toml`. No Compose override is needed. Make snapshot files readable by
the container user; ownership matching permits mode `600`, otherwise use `644`
inside the private host deployment directory. The same size/SHA-256 verification
applies; snapshot refresh remains an operator responsibility. Assets and private
configuration are never baked into the image.

### NAS: keep the deployment under ~/docker/

Use `~/docker/monocloud-to-subscription-link/` and the same two configuration
files. After the first-install copies above, create private host storage and
check the NAS account's IDs:

```sh
cd ~/docker/monocloud-to-subscription-link
mkdir -p data
chmod 700 . data
id -u
id -g
```

Edit the existing `.env`, retaining your management password, and set:

```dotenv
BIND_ADDRESS=0.0.0.0
PORT=8080
DATA_DIR=./data
APP_UID=1000
APP_GID=1000
```

Replace `1000` with the actual owner UID/GID. Set `server.public_url` in
`config.toml` to the NAS URL reachable by clients. Keep `data_dir = "/data"`;
Compose maps the NAS directory to that container path. Matching ownership lets
the configuration, templates and data remain private without unrelated NAS
permission changes.

```sh
chmod 600 .env config.toml
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

If SSH's PATH omits Docker, add the actual installation directory for that
session, for example `export PATH=/usr/local/bin:$PATH` on Synology.

### Upgrades, backups and routine commands

Back up `.env`, `config.toml`, persisted `/data`, any official `templates/` assets
and deployer `.deployment/` records privately, outside the active deployment
directory. Stop the service during a file-based state backup for a consistent
snapshot. For a named volume, back up its contents rather than assuming `data/`
exists. Preserve any custom `token_file` in the persistent mount as well.

Update project/release files without overwriting the two configuration files,
assets or runtime state. Keep the same Compose project name, then run
`docker compose up -d --build`. For an image built elsewhere, verify its target
architecture, transfer it with `docker save` / `docker load`, and run
`docker compose up -d --no-build`. Keep NAS-wide Docker settings unchanged.

For an amd64 NAS built from an ARM workstation, for example:

```sh
docker build --platform linux/amd64 -t monocloud-subscription:local .
```

Then stream that image over SSH to `docker load` on the NAS. Transfer only
selected release files and explicitly required private state/configuration.

```sh
docker compose logs --tail=50 subscription
docker compose restart subscription       # after changing existing TOML contents
docker compose up -d --force-recreate      # after changing .env or replacing mounts
docker compose down                       # retains data; do not add -v
```

If an editor replaces `config.toml` atomically, recreate the container so its
read-only file mount points at the new file. The image runs one Uvicorn process
as a non-root user. Uvicorn gives active requests up to 25 seconds to finish and
Compose allows 35 seconds before force-killing; very long generations can still
be cancelled. It needs no privileged mode, TUN device or server-side Tailscale.
Client Tailscale state belongs to the client.

### Migrate the earlier split configuration

Existing deployments may have `.local/container.toml`, `.local/service.env` and
a template-only `compose.override.yaml`. Back up the working deployment before
updating Compose; do not start a new data directory or overwrite private settings
with example values.

1. Stop only this service. Keep its project name, data location, UID/GID and port.
   Run `chmod 700 .` in the deployment root before moving private files out of
   `.local/` so other host users cannot read them.
2. Copy the existing `.local/container.toml` to root `config.toml`, preserving
   private values and container paths. Keep restrictive file permissions.
3. Add the existing `MONOCLOUD_WEB_PASSWORD` assignment from `.local/service.env`
   to root `.env`, retaining the previous deployment settings and literal password.
   Keep only one active assignment; do not execute or print these files.
4. Move `.local/templates/` to `templates/`; create an empty directory if no
   snapshot was configured. The configured in-container `/templates` stays the same.
5. Move deployment revision/status records to `.deployment/`. Retire the old
   private files and template-only override into the private backup. Inspect any
   customized override before retiring it; retain unrelated intentional settings.
6. Install the new `compose.yaml`, run `docker compose config --quiet`, then
   `docker compose up -d --no-build` with the existing image.
7. Verify management authentication, account/node refresh, unchanged subscription
   credentials/Tailscale choice and all subscription downloads. If verification
   fails, restore the previous files and mounts from backup and restart the prior
   deployment. Keep the backup until the reorganized service has been verified.

### Disposable container checks

```sh
docker build -t monocloud-subscription:local .
uv run --locked python scripts/check_container.py
uv run --locked python scripts/check_container.py --bind-data
```

These checks use fake credentials, disposable configuration and a random Compose
project. They remove only their own test volume, never the live deployment's
state. They cover required/literal passwords, non-root operation, read-only
config/templates, a 12-second in-flight login during graceful shutdown and
persisted login/subscription state after recreation.

Without Compose, run the same image with an explicit environment file, read-only
configuration mount and persistent `/data`. The default command uses
`/config/config.toml`. `.dockerignore` allowlists image inputs; Git ignores alone
do not prevent secrets entering builds. The multi-stage build leaves uv, build
sources and development tools out of the runtime image.

## Management credentials

The deployer chooses `MONOCLOUD_WEB_PASSWORD`; the application does not generate a
management password. HTTP Basic authentication uses username `admin`. This protects
the management page and APIs and is separate from MonoCloud account login and the
random subscription URL credential.

Supply the value through your deployment's private process environment. For the
README's direct Python example, put it in root `.env`, restrict that file's
permissions, and let `uv run --env-file .env` load it. Compose uses the same
variable in root `.env`. The file is
ignored by Git. Direct execution, a container or a process manager can supply the
same environment variable using their own private environment mechanism. Do not
put real passwords in committed files or process command-line arguments.

Startup identifies the management username and variable name without printing the
password. Someone opening the management page must obtain that password from the
deployer; the MonoCloud account password will not unlock its browser prompt.

With no management password configured, use direct loopback access only. Binding
beyond loopback requires the password. **Always set `MONOCLOUD_WEB_PASSWORD` when
using a reverse proxy or tunnel, even if the application listens on loopback.**
A local proxy can make external requests appear local; the Host-header check
does not protect an unauthenticated backend behind such a proxy.
Native client subscription downloads use a secret URL path, independently of
management Basic auth. The management page displays separate proxy-only and
proxy with Tailscale links. The credential for each link grants access to that
configuration alone.

## Listen address and client URL

The default listen address is `127.0.0.1:8080`. Configure `[server]` in private TOML;
CLI `--host` and `--port` override it. For a controlled home LAN, for example:

```toml
[server]
host = "0.0.0.0"
port = 8080
public_url = "http://192.168.1.10:8080"
```

Replace the example IP with your server's reachable address. The bind wildcard
is not a browser address. `public_url` is the base URL shown in subscription links;
without it, links use the management browser's origin. Other devices cannot
reach a loopback URL belonging to the server. A reverse-proxy URL may include a mount
prefix, for example `https://example.com/mono`. Configure the proxy to redirect
`/mono` to `/mono/`, strip `/mono` when forwarding requests, and route the entire
`/mono/` subtree to this service. Page assets and API calls resolve relative to
that trailing-slash page URL. Subscription URLs use the configured `public_url`.

Every device that uses the subscription must be able to reach the address and
port when importing/updating. For LAN deployment, confirm LAN/Wi-Fi connectivity and firewall permission for the exact
runtime executable. If loopback works but LAN connections reset, check that
executable's incoming-connection rule; checking only its application bundle can
miss a blocked executable. Do not disable the whole firewall for this service.

## Transport and reverse proxy

Controlled home-LAN HTTP is a transport assumption, not encryption. It exposes
management/account credentials, bearer subscription URLs and returned node
credentials to observers on that network. Use HTTPS for access across untrusted
networks. TLS termination remains a deployment choice.

When using an HTTPS reverse proxy:

- Set `MONOCLOUD_WEB_PASSWORD` on the backend regardless of its bind address.
- Forward the original `Host` and set `X-Forwarded-Proto`.
- Uvicorn trusts forwarded headers from loopback by default. For a proxy elsewhere,
  set `FORWARDED_ALLOW_IPS` in root `.env` to its specific trusted address and
  recreate the container. Compose explicitly forwards this setting; do not trust
  arbitrary client-supplied forwarded headers or use `*`.
- Preserve matching scheme/hostname/effective port for the management Origin check.
- Do not cache responses or record secret subscription paths/configuration bodies
  in the proxy's access/debug logs. Application access logs are disabled, and
  management/download responses use `no-store`.

The service distributes configuration; each client device connects to MonoCloud and
Tailnet itself. Subscription updates outside the home network require a reachable server
URL; that access method is not selected by the application.

## Runtime state and official templates

Preserve the configured `data_dir` and any separately configured `token_file`.
`subscription.json` stores the secret used to derive both current subscription
credentials, plus the original link's credential and saved Tailscale choice.
Losing this file changes automatically generated client URLs. Run one
application worker for this file store; path/permission semantics are described
in the README's [configuration section](../README.md#configuration-and-private-data).

Tailscale device state belongs to the client, not this server. Keep the same
client state directory across restarts and profile refreshes; follow the optional
Tailscale section in the client guide for authorization and verification.

Normal generation fetches the official manifest and template over HTTPS. If the
manifest's template list omits `Clash_ss`, the service downloads the asset from
its known official URL and checks it against a pinned size and SHA-256. For an
offline setup or a host that presents an automated-client challenge, configure
`template_dir` with an operator-provided official snapshot containing
`update.json` and `Clash_ss`. The same size and SHA-256 checks apply to the local
asset, including the pinned values when the manifest omits its entry. See the
[verification record](clash-verification.md).
