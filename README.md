# Restic Relay

A small single-job Restic runner and web dashboard. Python standard library, SQLite, Restic and OpenSSH run in one container. The scheduler retries failed commands and records output, exit code, duration and per-snapshot pack progress. A persistent volume holds history and the generated SSH identity.

## Setup

1. Copy `.env.example` to `.env` and set `DASHBOARD_PASSWORD` (login user `admin`).
2. Start with `docker compose up -d --build`. Open `http://localhost:8088` on the host or through an SSH tunnel. The default mapping is loopback-only. For remote use, put it behind an authenticated HTTPS reverse proxy or appropriate trusted network gateway.
3. Expand **SSH setup and notifications** in the dashboard and authorize the displayed public key for the dedicated offsite `backrest` account. Add it to the account’s authorized keys file, applying the intended server-side access restrictions. The private key remains in the persistent container volume.
4. Obtain the remote SSH host public key from a trusted source, e.g. its console (`cat /etc/ssh/ssh_host_ed25519_key.pub`). Prefix it with `backup.example.net ` and set `SSH_KNOWN_HOSTS` to that full line in `.env`. For a nonstandard port use `[host]:port`. No manual SSH config or host private-key mount is required.
5. Uncomment and adapt the repository and password mounts in `compose.yaml`. The source repository needs normal Restic locking access; passwords must be readable by UID 3000. Existing remote repository URIs can also be used. Configure `RESTIC_ARGS` as a JSON array, using the example with the actual container-visible source path or URI. The executable is always `restic`; shell expansion is deliberately disabled.
6. Recreate with `docker compose up -d`. Click **Run now** to test; check the resulting log and destination snapshot list. Then set `INTERVAL_SECONDS=21600` for six-hour replication and recreate again.
7. Optional: set `HEALTHCHECKS_URL` to a check ping URL. The runner sends start, success, and failure signals. Configure the external check with an expected period that accounts for run time and retries, plus a suitable grace time. Place that monitor outside the NAS to detect outages.

Scheduling uses the end of the last execution as its anchor. A missed interval runs once the container restarts; interrupted runs are recorded and retried on startup if scheduling is enabled. Manual runs reset the interval. `INTERVAL_SECONDS=0` disables automatic runs. The first configured scheduled job starts immediately. Cancellation sends SIGTERM to the Restic process group and escalates after 15 seconds. Only one job runs at a time.

Keep the `data` named volume when updating. Back it up securely because it contains the SSH private key. The last 100 executions are retained by default; logs are displayed up to the last 250 KB each. Restic copy progress is per transfer batch or snapshot, and may reset as copying advances. Other Restic commands still display their live logs. Retention and repository verification can continue to be managed in Backrest independently.

## Container images

GitHub Actions publishes a multi-platform image (Linux AMD64 and ARM64) to `ghcr.io/<owner>/<repository>` on every push to `main` and every `v*` tag. Pull requests build the image without publishing it. The workflow uses the repository's built-in `GITHUB_TOKEN` with package write permission.

- `latest`: most recent build from the default branch.
- `sha-<full commit SHA>`: exact source revision.
- `1.2.3` and `1.2`: version tags generated from a Git tag such as `v1.2.3`.

For the first publish, push the source to a GitHub repository with `main` as its default branch. After the workflow succeeds, open the repository's Packages page. To allow anonymous pulls, set the GHCR package visibility to public.

To deploy the published image, replace `build: .` in `compose.yaml` with `image: ghcr.io/<owner>/<repository>:latest` (use a version tag for reproducible deployments). Retain the `.env` and volume settings.

```sh
docker compose pull
docker compose up -d
```
