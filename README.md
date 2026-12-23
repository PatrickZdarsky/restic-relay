# Restic Relay

**A lightweight web dashboard for scheduled Restic commands.**

Restic Relay runs a single configurable Restic command on a schedule, tracks its output and progress, and keeps a history of every execution. It is designed primarily for copying snapshots between existing Restic repositories, making it easier to maintain an offsite replica as part of a 3-2-1 backup strategy.

The scheduler, dashboard, Restic, OpenSSH and SQLite run together in one Docker container. No external database, task runner or SSH agent is required.

## Features

- **Live dashboard** — current job status, last successful execution, next scheduled run and streaming command output.
- **Copy progress** — display pack transfer progress reported by Restic during repository replication.
- **Scheduling** — configurable intervals, automatic retries and catch-up after downtime.
- **Execution history** — persistent logs, timestamps, durations, attempt counts and exit codes.
- **Manual controls** — start or cancel the configured command from the dashboard.
- **SSH identity management** — an automatically generated, persistent Ed25519 key and a public key visible in the dashboard.
- **Notifications** — optional Healthchecks integration for failed and missed executions.
- **Docker deployment** — a single container with published AMD64 and ARM64 images.

Restic Relay uses Restic's native `copy` command for replication. Existing repositories managed by Restic directly, Backrest or another frontend can serve as the source or destination.

## Quick start

### Prerequisites

- Docker with Docker Compose.
- Access to the Restic repositories involved in your command.
- The repository passwords and, for SFTP, access to the remote SSH account.

Clone this repository and enter its working directory.

```sh
git clone https://github.com/PatrickZdarsky/restic-relay.git
cd restic-relay
cp .env.example .env
```

Edit `.env` and set `DASHBOARD_PASSWORD` to a strong password. Start with `RESTIC_ARGS=[]` and `INTERVAL_SECONDS=0` while you configure repository access.

```sh
docker compose up -d --build
```

Open [http://localhost:8088](http://localhost:8088) and sign in as `admin` using your configured password.

The default Compose file binds the dashboard to the host's loopback interface. For remote access, use an SSH tunnel or an HTTPS reverse proxy.

### Using a prebuilt image

The project's GitHub Actions workflow publishes images to GitHub Container Registry. Once an image is available, replace `build: .` in `compose.yaml` with its corresponding image reference.

```yaml
image: ghcr.io/patrickzdarsky/restic-relay:latest
```

Then start the container with the published image.

```sh
docker compose pull
docker compose up -d
```

Use a release tag in place of `latest` to pin the deployed version. The rest of the Compose and environment configuration remains identical.

## Configure a repository copy

A typical deployment has a primary repository on a local disk or NAS and a secondary repository reachable over SFTP.

```mermaid
flowchart LR
    A[(Primary Restic repository)] -->|restic copy| B[(Offsite Restic repository)]
    C[Restic Relay] -->|Runs and monitors| A
    C --> D[Web dashboard]
    C --> E[Healthchecks]
```

### 1. Make repository credentials available

Mount the source repository and password files into the container by adapting the volume configuration in `compose.yaml`.

```yaml
volumes:
  - data:/data
  - /srv/restic-repository:/repo
  - /srv/restic-secrets:/secrets:ro
```

The `/data` volume persists the job history, logs and SSH identity. The source repository needs the access required for normal Restic repository locking. The container runs as UID `3000`, so that user must have the necessary filesystem permissions and must be able to read the password files.

If the source repository is itself remote, use its Restic URI and provide the appropriate credentials instead of mounting a local repository.

### 2. Configure SSH access

On its first startup, Restic Relay creates an Ed25519 key pair in its persistent volume. Open **SSH setup and notifications** in the dashboard and copy the displayed public key.

Add the public key to the remote backup account's authorized keys. A dedicated SFTP-only account scoped to the destination repository is ideal for offsite replication.

Restic Relay requires host key verification. Obtain the remote server's SSH host public key from a trusted source, such as its console, where you can run the following command.

```sh
cat /etc/ssh/ssh_host_ed25519_key.pub
```

Add the server hostname followed by the public key to `SSH_KNOWN_HOSTS` in `.env`.

```dotenv
SSH_KNOWN_HOSTS='backup.example.net ssh-ed25519 AAAA...'
```

Replace `AAAA...` with the actual public key. If the SSH server uses a nonstandard port, the known-hosts entry uses the format `[backup.example.net]:2222`. Multiple known-hosts entries can be supplied in a quoted multiline environment value.

The application generates its OpenSSH client configuration at startup. The generated private key stays in the `/data` volume between deployments, so no host SSH configuration or private key mount is needed.

### 3. Set the Restic command

Configure `RESTIC_ARGS` in `.env` as a JSON array containing the arguments to pass to Restic.

```dotenv
RESTIC_ARGS=["-r","sftp:backrest@backup.example.net:/restic","--password-file","/secrets/offsite-password","--retry-lock","30m","--verbose","copy","--from-repo","/repo","--from-password-file","/secrets/local-password"]
```

This executes the equivalent of the following command.

```sh
restic -r sftp:backrest@backup.example.net:/restic \
  --password-file /secrets/offsite-password \
  --retry-lock 30m \
  --verbose copy \
  --from-repo /repo \
  --from-password-file /secrets/local-password
```

Both repositories must already be initialized. The command can include any valid Restic arguments, including backend options, snapshot filters and password file paths. Each array element is passed verbatim as an argument to the Restic executable. Shell expansion and pipelines are not supported.

### 4. Test and enable scheduling

Recreate the container to apply the updated configuration.

```sh
docker compose up -d
```

Click **Run now** in the dashboard to test the copy. Review the execution log and confirm that the expected snapshots appear in the destination repository.

Once the first copy succeeds, set the desired interval in `.env`. For example, an interval of six hours is configured as follows.

```dotenv
INTERVAL_SECONDS=21600
```

Recreate the container again to enable scheduling. An interval is measured from the completion of the previous execution, including retry attempts. Manual runs reset that interval.

## Configuration reference

All settings are provided through environment variables, typically using the `.env` file included with the Compose deployment.

| Variable | Default | Description |
| --- | --- | --- |
| `DASHBOARD_PASSWORD` | Required | Password for the `admin` dashboard account. |
| `RESTIC_ARGS` | `[]` | JSON array of arguments for the single Restic command. |
| `INTERVAL_SECONDS` | `21600` | Time between completed execution and the next scheduled run. Set `0` for manual execution only. |
| `RETRIES` | `2` | Additional attempts after a failed execution. |
| `RETRY_DELAY_SECONDS` | `300` | Delay between retry attempts, in seconds. |
| `KEEP_RUNS` | `100` | Number of recent executions and associated logs to retain. |
| `RESTIC_PROGRESS_FPS` | `0.1` | Frequency of Restic progress updates, in updates per second. |
| `SSH_KNOWN_HOSTS` | Empty | Verified SSH host key entries in OpenSSH known-hosts format. |
| `HEALTHCHECKS_URL` | Empty | Healthchecks ping URL for external job monitoring. |
| `DATA_DIR` | `/data` | Persistent directory for history, logs and the SSH identity. |

The example `.env` intentionally sets the interval to `0` so you can configure and test a command before enabling scheduled execution. Restart the container after changing environment variables.

## Notifications and monitoring

Restic Relay integrates with [Healthchecks](https://healthchecks.io/) to report job starts, successful completions and final failures. Create a check and configure its ping URL.

```dotenv
HEALTHCHECKS_URL=https://hc-ping.com/<check-uuid>
```

Select a check period and grace time that account for the configured interval, the expected duration of a copy and any retries. Hosting the monitoring service independently of the backup host allows it to detect missed executions, including host and network outages.

Keep this URL private because it acts as a credential for reporting the check's status.

## Execution behavior

- Only one execution of the configured command can run at a time.
- When scheduling is enabled, the first run starts automatically if there is no history.
- Missed schedules are processed after the container restarts. Jobs interrupted by an unexpected shutdown are recorded and retried on startup.
- A failed command is retried up to the configured retry count. Healthchecks receives the final result after the attempts complete.
- Cancellation sends `SIGTERM` to the Restic process group and escalates after 15 seconds if it has not exited.
- The live progress indicator reflects the current Restic copy batch or snapshot, so the percentage can reset as copying advances. Other commands still display their live logs.
- Each run's log is retained on disk, while the dashboard displays up to the latest 250 KB of its output.

Restic Relay can execute any Restic command supplied through `RESTIC_ARGS`, but monitors and schedules just one command per container. Separate repository retention and integrity-check schedules can continue to be handled by existing tools such as Backrest.

## Updating

For an image-based deployment, pull the new image and recreate the container.

```sh
docker compose pull
docker compose up -d
```

For a source-based deployment, pull the latest source and rebuild.

```sh
git pull
docker compose up -d --build
```

Preserve the named `data` volume to retain history and the SSH key. Back up this volume securely, as it includes the private SSH identity. Keep `.env`, password files and repository credentials outside version control.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Dashboard reports **Not configured** | Set a non-empty `RESTIC_ARGS` array and recreate the container. |
| SSH authentication fails | Confirm the dashboard's public key is authorized for the correct remote user. |
| SSH host verification fails | Check the pinned host public key and hostname in `SSH_KNOWN_HOSTS`. Verify any key changes with the remote server administrator. |
| Restic reports permission denied | Verify UID `3000` can read the credentials and access the mounted repositories. |
| Repository is locked | Inspect the log for competing maintenance jobs or backups. Configure Restic's `--retry-lock` option to wait for transient locks. |
| Healthchecks reports an overdue job | Check the scheduler interval, command duration, retry settings and connectivity to the monitoring service. |

Container logs can also be inspected directly.

```sh
docker compose logs -f relay
```

## Development and container publishing

The application uses the Python standard library, a small HTML/CSS/JavaScript dashboard and SQLite. The container bundles Restic and OpenSSH.

```sh
docker build -t restic-relay:local .
```

The GitHub Actions workflow builds Linux AMD64 and ARM64 images and publishes them to `ghcr.io/patrickzdarsky/restic-relay` on pushes to `main` and version tags. Pull requests build images for validation.

| Image tag | Example | Meaning |
| --- | --- | --- |
| `latest` | `latest` | Latest default-branch build. |
| `sha-<commit>` | `sha-abc123…` | Exact Git commit. |
| Version | `1.2.3` | Release from Git tag `v1.2.3`. |
| Minor version | `1.2` | Latest published release within that minor version. |

The workflow authenticates with GitHub's built-in `GITHUB_TOKEN` and package write permission. To distribute images to anonymous clients, set the GHCR package visibility to public after the initial publish.

## Related projects

- [Restic](https://restic.net/) — encrypted and deduplicated backups.
- [Restic documentation](https://restic.readthedocs.io/) — repository setup, snapshot replication and recovery.
- [Healthchecks](https://healthchecks.io/) — scheduled job monitoring and notifications.
