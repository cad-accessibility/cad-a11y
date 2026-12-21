# Deployment Guide

This document describes how code moves from a merged pull request to a running server.
It is written for maintainers. Contributors who only open pull requests do not need to read this.

## Quick summary

- Merging a PR to `master` on GitHub automatically deploys to **staging**.
- Creating a GitHub Release (a `v*` tag) automatically deploys to **production**.
- No one needs to touch GitLab manually for normal releases. The bridge is already configured.

## Environments

| Environment | URL | Trigger |
|---|---|---|
| Staging | https://cada11y-test.cs.washington.edu | Every merge to `master` on GitHub |
| Production | https://cada11y.cs.washington.edu | Every `v*` tag / GitHub Release |

## How it works

GitHub is the source of truth for code. The CSE lab machines run the actual servers via GitLab CI.
A GitHub Actions workflow (`mirror-to-gitlab.yml`) bridges the two: it pushes `master` and release tags
from GitHub to GitLab after every merge, which triggers the GitLab CI deploy jobs.

```
PR merged to master on GitHub
        |
        v
mirror-to-gitlab.yml (GitHub Actions) pushes master -> GitLab via HTTPS
        |
        v
GitLab CI: deploy_research_test fires -> staging server updated
```

```
GitHub Release created (tag v0.x.y)
        |
        v
mirror-to-gitlab.yml pushes the tag -> GitLab via HTTPS
        |
        v
GitLab CI: deploy_research_prod fires -> production server updated
```

## Credentials used by the automated mirror

The `mirror-to-gitlab.yml` GitHub Actions workflow authenticates to GitLab using a GitLab **project access token**.
SSH is not used because the UW CS GitLab server blocks authentication
from GitHub Actions runner IPs (Azure data-center ranges) on port 22.

The credential chain:

1. **Project access token created on GitLab**: a project-scoped token with `write_repository` access,
   created at `GitLab repo > Settings > Access Tokens`. It can push to this repository and nothing else.
   Project access tokens expire, so it has to be rotated before its expiry date.

2. **Token stored as a GitHub Actions secret**: the token value is stored in the GitHub repository
   at `Settings > Secrets and variables > Actions` under the name `GITLAB_HTTPS_TOKEN`.
   GitHub encrypts it at rest. It is only injected into GitHub Actions runner environments and is never
   printed in logs.

3. **Workflow uses the token at runtime**: when `mirror-to-gitlab.yml` runs, it reads the token from the
   step's environment and pushes via HTTPS to this URL, without saving it as a git remote:
   ```
   https://oauth2:<GITLAB_HTTPS_TOKEN>@gitlab.cs.washington.edu/make4all/cad-a11y.git
   ```
   The checkout doesn't keep GitHub's token, and the runner is ephemeral: all credentials are gone when the
   job finishes.

This is a **service-account credential** not tied to any individual person's GitLab account.
Individual maintainers use their own personal SSH keys for manual deployments (see below).

### The usage report's password

The workflow reads one more secret, `CAD_A11Y_USAGE_PASSWORD`: the password for `/usage` (see the README's
"Usage report" section). The password itself never leaves the GitHub runner. The workflow hashes it with
scrypt and sends the hash, base64-encoded, as a push option
(`-o ci.variable=CAD_A11Y_USAGE_PASSWORD_HASH_B64=...`), which sets that variable on the GitLab pipelines the
push starts. Base64 because GitLab expands the `$name` parts of a raw hash. `scripts/docker_compose_build.sh`
decodes it and `docker-compose.yml` passes it into the container. With the secret unset the workflow sends no
push option and the report is off.

This only works if GitLab lets the mirror's token set pipeline variables. Check both before relying on it:

- `Settings > CI/CD > Variables > Minimum role to use pipeline variables`. GitLab's default for self-managed
  projects is Maintainer. A group Owner can switch projects that have never used pipeline variables to
  "No one allowed" (GitLab 18.4 and later), and only an Owner can change it back from that or from Owner.
- `Settings > Access Tokens`: the mirror's project access token's role must be at least that minimum.

If either falls short, GitLab refuses the variable ("Insufficient permissions to set pipeline variables")
and creates no deploy pipeline, while the GitHub push itself succeeds, so the mirror job can stay green with
nothing deployed. After the first merge that sends the hash, check `CI/CD > Pipelines` for a `master`
pipeline whose `deploy_research_test` job ran, and after the first release tag, for the tag's
`deploy_research_prod` job. To stop sending the hash, delete the `CAD_A11Y_USAGE_PASSWORD` secret: the
workflow then pushes exactly as before.

The hash is visible to anyone who can see the pipeline's variables in GitLab. That is the same exposure the
study panels' token hashes already have in this repository: scrypt makes guessing a long random password from
its hash impractical.

## Manual deployment (using your own GitLab access)

If you need to deploy outside the normal PR-merge flow — for example to roll back quickly or test a hotfix
without going through a full PR — you can push directly to GitLab using your personal credentials.

### One-time setup per maintainer

Add GitLab as a second remote in your local clone:

```bash
git remote add gitlab git@gitlab.cs.washington.edu:make4all/cad-a11y.git
```

Verify your SSH key has push access:

```bash
ssh -T git@gitlab.cs.washington.edu
# Expected: Welcome to GitLab, @yourusername!
```

If this fails, add your SSH public key to your GitLab account at `User Settings > SSH Keys`.

### Deploy to staging

```bash
git push gitlab master
```

### Deploy a release to production

```bash
git push gitlab v0.x.y
```

A manual push carries no usage-report hash, so the deploy it starts turns `/usage` off. To keep it on, send
the hash the way the workflow does. The first line asks for the password twice and stops if they differ.
Your own GitLab role has to meet the minimum role for pipeline variables described above, and the push has to
carry a new commit or tag: one GitLab already has starts no pipeline.

```bash
usage_hash="$(python3 -m app.usage_report hash)" && \
  usage_option="ci.variable=CAD_A11Y_USAGE_PASSWORD_HASH_B64=$(printf '%s' "$usage_hash" | base64 | tr -d '\n')" && \
  echo "Hash ready."
```

Once that prints `Hash ready.`, push in the same shell:

```bash
git push -o "$usage_option" gitlab master    # staging
git push -o "$usage_option" gitlab v0.x.y    # production
```

### Roll back staging

```bash
git push gitlab <good-commit-sha>:refs/heads/master --force-with-lease
```

### Roll back production

```bash
git push gitlab v0.3.0   # last known-good tag
```

## If the automated mirror breaks

Check GitHub Actions > "Mirror to GitLab" for the failure reason. Common causes:

- The project access token expired or was revoked: rotate it (see [Rotating the mirror credentials](#rotating-the-mirror-credentials)).
- The token stored in `GITLAB_HTTPS_TOKEN` does not match an active token on GitLab: rotate it, which creates a new token and stores it in the secret.
- GitLab HTTPS is unreachable from GitHub Actions: check `gitlab.cs.washington.edu` status.
- GitLab's `master` has commits GitHub's doesn't, for example after a fix pushed straight to GitLab: the mirror pushes without force, so GitLab rejects it. Don't force-push either side. Fetch GitLab's `master` and merge it, unchanged, into a branch on GitHub, then merge that branch's PR and re-run the mirror. Its push then fast-forwards GitLab. Cherry-picking the commits instead gives them new hashes, so GitLab still rejects the push.
- The job is green but nothing deployed: GitLab refused the pipeline variable. See the pipeline-variable settings above.

While the mirror is broken, maintainers can deploy manually using their own GitLab SSH access.

## Rotating the mirror credentials

The rotation procedure and its script are in the maintainer runbook on the GitLab project's wiki, which only
project members can read. Afterwards, re-run "Mirror to GitLab" from the Actions tab.

## GitLab CI configuration reference

The file `.gitlab-ci.yml` defines two jobs:

- `deploy_research_test` — runs on every push to `master`; runs `docker compose up -d --build` on staging
- `deploy_research_prod` — runs on every `v*` tag; runs `docker compose up -d --build` on production

Both jobs then run `scripts/wait_for_deploy.sh`, which fails the job if the deploy did not actually come up. `docker compose up -d` returns as soon as the container is *created*, not once the app is serving, so without that step a job reports success against a site returning 503. That is how the 2026-07-22 outage reached users. The script waits for the container's own healthcheck and then probes the public URL, because those fail for different reasons: the healthcheck catches an app that will not start, and the URL probe additionally catches a broken proxy in front of a healthy container.

Do not edit `.gitlab-ci.yml` without understanding these implications.

## Verifying a deployment

After a deploy, or any time the site is behaving oddly, run this on the server from the directory holding `docker-compose.yml`:

```bash
bash scripts/verify_deploy_state.sh
```

It is read-only and checks the things that have actually broken here before: the container is running and healthy, all five volumes exist, every data directory is writable by the container user, the app can open its database, and uploads are being stored separately from the models that ship with the app. It prints OK or FAIL per check and exits non-zero if any failed.

If it reports more files in the model directory than the image ships, those are left over from before uploads were separated, or from the removed `/ingest`. `docker-compose.yml` keeps them out of the model list. See the README section on where models are stored.

## Compose configuration reference

After the 2026-07-22 outage, CSE recommended moving off container-local directories to Docker named volumes and sent an amended `docker-compose.yml`.

**That file has now been compared against ours and there is nothing to adopt.** Normalised through `docker compose config`, their file and what we already run resolve to identical configuration. The only textual differences are line endings, the indentation of the volume keys, and a comment.

One thing not to copy back. Their file still carries the pre-existing comment saying the four subdirectories "must exist on the host and be writable by UID 48 (apache)". With named volumes that is no longer true, and it is precisely the requirement the change was made to remove. Following it would mean creating and chowning host directories to no effect. Our comment describes the current behaviour instead.

To repeat the comparison against any future file they send:

```bash
docker compose -f their-file.yml config > /tmp/theirs.yml
docker compose -f docker-compose.yml config > /tmp/ours.yml
diff -u /tmp/theirs.yml /tmp/ours.yml
```

For reference, what we run and why:

| Concern | What we run | Why |
| --- | --- | --- |
| Volume type | Docker-managed named volumes | Their recommendation. Avoids depending on the NFS share granting UID 48 write access |
| Volume names | `models`, `uploads`, `renders`, `logs`, `db` | `uploads` is newer than their advice; it keeps participant uploads separate from the shipped models |
| Ownership | `chown -R apache /project` in the Dockerfile before `USER apache` | Runs as root at build time so the volumes inherit UID 48 on first mount |
| Runtime user | UID 48 (`apache`) | Matches the user the hosting NFS share grants write access to |
| Restart policy | `unless-stopped` | Survives a host reboot without restarting a container an operator stopped deliberately |
| Port mapping | `${HOST_PORT:-8635}:6969` | Apache proxies to the host port |
| Healthcheck | `curl -f` against the app root, 30s interval, 60s start period | The deploy jobs gate on this |
| Host-specific config | `.env`, optional | Nothing host-specific is committed |

The `uploads` volume and `UPLOAD_MODEL_DIR` are newer than their advice. They keep participant uploads out of the directory holding the models that ship with the app, which is what stops every upload being served to every visitor.

## How many people it serves at once

The app runs under [waitress](https://docs.pylonsproject.org/projects/waitress/), a production WSGI server,
in one process with 512 threads (`SERVER_THREADS` in `app/server.py`). Pages that stay open hold threads:

| Page | Threads held |
| --- | --- |
| A viewer tab | 1, for `/events` |
| A study participant's page | 2, for `/events` and the study's `/stream` |
| A study's control panel | 1, for its stream |

A page keeps its threads while it is open, and until waitress sees its connection close after it closes or
reloads. Behind Apache that can take until the next heartbeat, up to 25 seconds, when Apache's own write to the
browser fails.

`app/limits.py` caps the streams open at once: 300 `/events` streams in all and 60 from one address (`MAX_STREAMS`
and `MAX_STREAMS_PER_CLIENT`), and 100 participant streams across the studies. Past a cap a new stream gets a 503. The pool is
sized from those caps with 112 threads to spare, so streams alone, control panels aside, cannot fill it.

If every thread is taken all the same, every other request waits until one frees: page loads, renders and `/health`. The
container log shows waitress's `Task queue depth` warning. Docker then marks the container unhealthy, and the
`unless-stopped` restart policy does not restart an unhealthy container, so the site stays stuck until pages
close. A deploy made while more pages are open than there are threads can fail the same way, when they all
reconnect to the new container at once.

Renders are a separate limit: they queue behind one lock, so each waits for every render ahead of it, however
many threads there are. A render waiting its turn holds a thread too, so a burst of renders on top of many open
pages fills the pool sooner than the table says.

To serve more pages, raise `MAX_STREAMS`; `SERVER_THREADS` and the connection limit in `SERVER_OPTIONS` follow it. Do not run more than one
process: the render caches, the model warm-up queue and the `/events` clients all live in the one process.

## Where data lives

All persistent data is in Docker-managed named volumes, not on the host filesystem. There are five:

| Volume | Contents |
| --- | --- |
| `models` | The models that ship with the app, seeded from the image on every start |
| `uploads` | Models uploaded by visitors |
| `db` | The usage database (`usage.db`), the email addresses from the welcome dialog (`contacts.db`), each study's database under `studies/`, and the comparison study's (`study.db`) |
| `renders` | Render output |
| `logs` | Braille send logs, each study's session logs under `studies/<slug>/`, and the comparison study's under `study/` |

Two consequences that have caught us out before.

**This data is not in the old host location and is outside host-level backups.** Before the move to named volumes it lived under a path on the NFS share. It no longer does, and nothing on the host is backing it up.

**`docker compose down -v` destroys it.** That includes every uploaded model and the entire usage database. Use plain `docker compose down` to stop the app. There is no undo and no copy elsewhere.

**Study data is in there too, and it cannot be regenerated.** A study session is a person's hour; unlike the usage database, losing it means running someone again. Each study keeps a database under `db/studies/` and its session logs under `logs/studies/<slug>/`, both covered by the backup command below. Back them up after every session rather than only before risky operations. The comparison study's data is still at `db/study.db` and `logs/study/`, and nothing removes it.

### Studies

Which studies a server runs is decided by each study's status in `app/studies/definitions/`, not by anything on the server except the one variable below that servers leave unset. [STUDIES.md](STUDIES.md) has the details. In short:

* An open study serves its participant page at `/studies/<slug>` and its control panel at `/studies/<slug>/control`. A closed one serves the panel's data downloads and nothing else. Drafts and retired studies serve nothing, and `/study` is gone.
* Every panel needs its study's token, entered once in a sign-in form. The token is never in a URL, so it is in no proxy log. A study without a token is refused at start-up, and the start-up log says why.
* The server never sets a study's token in `.env`; the hash is in the study's definition. `STUDY_CONTROL_TOKEN` no longer does anything and can be removed from a server's `.env`.
* `CAD_A11Y_OPEN_STUDIES` serves a draft study, for piloting it on a development machine. Leave it unset on the servers. The example study, whose panel token is published, also needs `CAD_A11Y_ALLOW_EXAMPLE_STUDY=1`, which `docker-compose.yml` never passes. Never set it on a server, in the environment or in `.env`: anyone could then sign in to the example's panel and write sessions into the server's volume.
* A closed study's database is only read. A server that does not have it says so on every download, and creates nothing.
* `CAD_A11Y_VERSION` is set by `scripts/docker_compose_build.sh` from the pipeline's tag or commit, and every study session records it.

Getting a study's data off a server needs no shell access: close the study, and download the zip from its panel or with `scripts/download_study_data.sh`.

### Backing up

Run this on the server before anything risky, such as a volume rename, a data migration, or the first deploy after a change to how storage works:

```bash
mkdir -p ~/cada11y-backup && cd ~/cada11y-backup
for v in db uploads models logs renders; do
  docker run --rm -v "cad-a11y_${v}:/data" -v "$PWD:/backup" alpine \
    tar czf "/backup/${v}.tar.gz" -C /data .
done
ls -la
```

The volume names are prefixed with the compose project name, which is the directory the compose file sits in. Confirm them with `docker volume ls` rather than assuming.

### Restoring

```bash
cd ~/cada11y-backup
docker compose down
for v in db uploads models logs renders; do
  docker run --rm -v "cad-a11y_${v}:/data" -v "$PWD:/backup" alpine \
    sh -c "rm -rf /data/* && tar xzf /backup/${v}.tar.gz -C /data"
done
docker compose up -d
```

Restoring overwrites whatever is in the volume. Take a fresh backup first if the current contents might matter.

To put back one study's database rather than the whole volume, stop the app first, and delete the `-wal` and `-shm` files beside the one being replaced before copying the restored file in. They belong to the old file, and SQLite would read them against the new one.

## If the site returns 503

A 503 from Apache means the proxy cannot reach the app container. Work outward from the container.

1. **Is the container running and healthy?**

   ```bash
   docker compose ps
   ```

   `Exit` or `unhealthy` means the app itself failed. `docker compose logs --tail=100 app` will usually say why.

2. **Can the app open its database?** This was the cause of the 2026-07-22 outage. Look for a SQLite permission or path error in the logs. The container runs as UID 48 (`apache`), and every data directory has to be writable by it.

3. **Do all five volumes exist?**

   ```bash
   docker volume ls | grep cad-a11y
   ```

   A missing volume is created empty on the next start, so the app may come up looking healthy while its data is gone. Check before assuming a fresh start is safe.

4. **Did the deploy actually run?** Check the GitLab pipeline. If a job is green but the site is down, the health check step is missing or was removed.

5. **Are the model directories what you expect?**

   ```bash
   docker compose exec app sh -c 'ls /project/data/models | wc -l; ls /project/data/uploads | wc -l'
   ```

   The models directory should hold the shipped built-ins plus anything left over from before uploads were separated or from the removed `/ingest`. `docker-compose.yml` keeps those out of the model list. `scripts/cleanup_ingest_models.py` reports the leftovers and removes them with `--apply`. See the README section on where models are stored.

## Contacts

If a CSE lab runner is offline or a server is unreachable, contact the lab system administrator.
The mirror token is stored in GitHub repository secrets; do not share it via chat or email.
