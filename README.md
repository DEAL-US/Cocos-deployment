# Cocos-deployment

[![Model service](https://github.com/DEAL-US/Cocos-deployment/actions/workflows/model-service.yml/badge.svg)](https://github.com/DEAL-US/Cocos-deployment/actions/workflows/model-service.yml)

Deployment of [Cocos](https://github.com/DEAL-US/Cocos) with the services it needs. A deployment has three parts:

- **Cocos**, the web application.
- **The bio service**, which assembles reads and annotates assemblies. For development it can be replaced by a mock that answers at once with example results.
- **The model service**, which runs the prediction models that do not run in Cocos itself, such as AMRFinderPlus.

| Folder or file      | What                            |
| ------------------- | ------------------------------- |
| `cocos/`            | Cocos, as a Git submodule       |
| `bio-service/`      | The bio service                 |
| `mock-bio-service/` | The mock of the bio service     |
| `model-service/`    | The model service               |
| `deploy.py`         | Starts the three parts together |

## Requirements

- Docker, with Docker Compose.
- Python 3.9 or later, to run `deploy.py`.
- For the real bio service, a Bakta database (see [Bakta database](#bakta-database)) and a machine with enough resources for the jobs. They depend on the input and the tools, but 8 CPUs and 32 GB of memory are enough for most jobs.

Clone the repository with its submodule:

```bash
git clone --recurse-submodules https://github.com/DEAL-US/Cocos-deployment.git
```

If you have already cloned it without the submodule, run `git submodule update --init`.

## Usage

`deploy.py` builds the images and starts the three parts. Run it from the root of the repository.

**For development**, start Cocos with the mock of the bio service. You may access Cocos at `http://localhost:8080`. The [development guide](https://github.com/DEAL-US/Cocos/blob/main/docs/development.md) explains how to work on it.

```bash
python deploy.py --mock
```

**With the real bio service**, download a Bakta database once and start everything:

```bash
python deploy.py --download-bakta-db light
python deploy.py
```

**For production**, start the production stack of Cocos with the real bio service. Before starting, `deploy.py` prepares `cocos/.env.prod`. It creates the file if needed, generates its secrets and stops if a required value, such as the domain, is still missing. The [production guide](https://github.com/DEAL-US/Cocos/blob/main/docs/production.md) of Cocos explains the rest.

```bash
python deploy.py --prod
```

There is no mock of the model service because its tools are light enough to run in development. The model service is started with the real tools, and its jobs run in the same way as in production.

These options can be added to the commands above:

| Option         | What it does                                                                                                                  |
| -------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `--no-build`   | Starts the containers without rebuilding the images                                                                           |
| `--expose-api` | Also publishes the APIs of the bio service (port 8000) and the model service (port 8002) on `127.0.0.1`, to test them by hand |
| `--down`       | Stops and removes every container instead of starting them                                                                    |

Once started, each part is at these addresses:

| Part                    | Address                                                                         |
| ----------------------- | ------------------------------------------------------------------------------- |
| Cocos                   | `http://localhost:8080` in development, and port 80 or its domain in production |
| Mock of the bio service | `http://localhost:8001`, only from this machine                                 |
| Bio service             | `http://bio-assembly-api:8000`, only inside the Docker network `cocos-network`  |
| Model service           | `http://model-api:8000`, only inside `cocos-network`                            |

The containers that write files to this machine run as the user who runs `deploy.py`, or as UID 1000 when that user is root or on Windows. Set `COCOS_UID` and `COCOS_GID` to use another user.

### Adapting a deployment to a machine

To change the resources of a part, such as its threads or memory, write the changes in a Docker Compose override file next to its compose file. `deploy.py` uses the file when it exists, and Git ignores it, so the files of the repository stay as they are.

| Part               | Override file                                   |
| ------------------ | ----------------------------------------------- |
| Bio service        | `bio-service/docker-compose.override.yml`       |
| Model service      | `model-service/docker-compose.override.yml`     |
| Mock               | `mock-bio-service/docker-compose.override.yml`  |
| Cocos, development | `cocos/docker/docker-compose.override.yml`      |
| Cocos, production  | `cocos/docker/docker-compose.prod.override.yml` |

Docker Compose will [merge](https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/) it with the original compose file, so the override file should only contain the changes you want to make. For example, this gives the worker of the model service a single process and two CPUs:

```yaml
services:
  model-worker:
    command:
      ["celery", "-A", "tasks", "worker", "--loglevel=info", "--concurrency=1"]
    deploy:
      resources:
        limits:
          cpus: "2"
```

## Bio Service

The bio service assembles Illumina reads with SPAdes and ONT reads with Raven or Flye, and annotates assemblies with Bakta. Each job reports the versions of the tools and databases it used.

| Container                       | What                                        |
| ------------------------------- | ------------------------------------------- |
| `bio-assembly-api`              | The HTTP API (FastAPI and Gunicorn)         |
| `bio-celery-worker`             | Runs the assembly and annotation jobs       |
| `bio-celery-maintenance-worker` | Cleans up the jobs whose worker stopped     |
| `bio-celery-beat`               | Schedules that cleanup                      |
| `bio-redis`                     | Redis, for Celery and the state of the jobs |
| `bio-flower`                    | Flower, to monitor the workers (optional)   |

The API has no authentication, so it publishes no port and only Cocos reaches it, through `cocos-network`. Flower has no authentication either. It starts with the `monitoring` profile and listens only on `127.0.0.1:5555`, so on a server it is reached through an SSH tunnel.

To start the bio service on its own, run this from its folder:

```bash
docker network create cocos-network   # if it does not exist yet
docker compose -p bio-service up --build -d
```

Adding `-f docker-compose.yml -f docker-compose.dev.yml` also publishes the API on `127.0.0.1:8000`, the address that `test.http` uses.

### Bakta database

Bakta needs its own database, which is downloaded once into `bio-service/data`. Bakta 1.12 uses version 6 of the database, which comes in two types ([Zenodo record](https://doi.org/10.5281/zenodo.14916843), [Bakta documentation](https://github.com/oschwengers/bakta#database)).

| Type    | Download | On disk | What                                                                      |
| ------- | -------- | ------- | ------------------------------------------------------------------------- |
| `light` | 1.3 GB   | 3.9 GB  | Faster and enough for most uses                                           |
| `full`  | 32 GB    | 84 GB   | More specific annotations of the coding genes, and Bakta's recommendation |

To download it, run `python deploy.py --download-bakta-db light` (or `full`). The download runs inside the bio service image, so Bakta does not need to be installed on the machine. If the download is interrupted, run the command again. If the database is already there, nothing is downloaded.

You may download both databases, and `BAKTA_DB_TYPE` chooses which one the service uses.

The Bakta database includes a copy of the AMRFinderPlus database, which is released more often. When a worker starts, it downloads the latest version of that copy if there is one. Without internet, the worker keeps the version it has.

### Configuration

The bio service works without configuration. Two settings can be changed in `bio-service/.env`, which is a copy of `bio-service/.env.example`.

| Variable                | Default | What                                                   |
| ----------------------- | ------- | ------------------------------------------------------ |
| `BAKTA_DB_TYPE`         | `light` | Bakta database (`light` or `full`)                     |
| `DEFAULT_ONT_ASSEMBLER` | `raven` | Assembler of an ONT assembly that does not ask for one |

The rest are set in `docker-compose.yml`, which also limits the worker to 4 CPUs and 16 GB of memory. Adapt them to the machine with an [override file](#adapting-a-deployment-to-a-machine).

| Variable                                                 | Default          | What                                                      |
| -------------------------------------------------------- | ---------------- | --------------------------------------------------------- |
| `DEFAULT_MIN_CONTIG`                                     | `500`            | Minimum length of the contigs of an assembly, in bases    |
| `DEFAULT_ILLUMINA_THREADS`, `DEFAULT_ILLUMINA_MEMORY_GB` | `4`, `16`        | Threads and memory of an Illumina assembly                |
| `DEFAULT_ONT_THREADS`                                    | `4`              | Threads of an ONT assembly                                |
| `DEFAULT_ANNOTATION_THREADS`                             | `4`              | Threads of an annotation                                  |
| `ASSEMBLY_SOFT_TIMEOUT`, `ASSEMBLY_HARD_TIMEOUT`         | `72000`, `75000` | Time an assembly may run, in seconds (20 hours)           |
| `ANNOTATION_SOFT_TIMEOUT`, `ANNOTATION_HARD_TIMEOUT`     | `36000`, `39000` | Time an annotation may run, in seconds (10 hours)         |
| `CELERY_CONCURRENCY`                                     | `1`              | Jobs a worker runs at the same time                       |
| `WORKERS`, `WORKER_TIMEOUT`                              | `2`, `120`       | Gunicorn workers of the API, and their timeout in seconds |
| `STALE_JOB_CLEANUP_INTERVAL_SECONDS`                     | `300`            | How often the jobs whose worker stopped are cleaned up    |
| `WORKDIR_PATH`                                           | `/data/workdir`  | Folder of the files of the jobs                           |

The soft limit stops a job cleanly, and the hard one stops it by force if it is still running. When raising one, raise the other too.

## Model Service

The model service runs the prediction models that do not run in Cocos itself. Each tool has its own conda environment, so tools with conflicting dependencies share one image.

In Cocos, each model of the service is a folder with only its descriptor, which says where its jobs go (see [Extending Cocos](https://github.com/DEAL-US/Cocos/blob/main/docs/extending.md#add-a-model-that-runs-in-the-model-service)). Cocos uses this API:

| Endpoint                | What                                                                     |
| ----------------------- | ------------------------------------------------------------------------ |
| `GET /models`           | The tools, the inputs they need and the versions of their software       |
| `POST /predict/<model>` | Starts a job with one file per input and, optionally, the organism       |
| `GET /jobs/<id>`        | The status of the job, why it failed if it did, and the software it used |
| `GET /jobs/<id>/result` | Its results, in the same format for every tool (see `results.py`)        |
| `GET /jobs/<id>/raw`    | The output of the tool itself                                            |

### Add a tool

A tool is a folder of `model-service/tools/` with the name of the model it runs.

```
model-service/tools/<name>/
├── environment.yml   # its conda environment, with pinned versions
├── setup.sh          # optional, runs once when the image is built (e.g. to download a database)
└── tool.py           # INPUTS, run() and software()
```

`tool.py` declares the files the tool needs in `INPUTS`, runs it in `run()` and reports the versions of what it uses in `software()`. `run()` raises `registry.InputError` when the tool fails because of its input. See `tools/amrfinderplus/` for a complete example.

### AMRFinderPlus

`tools/amrfinderplus/` runs [AMRFinderPlus](https://github.com/ncbi/amr) on an assembly and interprets its hits with [AMRrules](https://github.com/AMRverse/AMRrules) (see `tool.py`). Its database is downloaded when the image is built, and Docker reuses it in later builds, so a newer version needs `docker compose build --no-cache` in `model-service`. Each job reports the version it used.

### Configuration

The model service has no `.env`. Its settings are environment variables in `docker-compose.yml`, which also limits the worker to 4 CPUs and 8 GB of memory. Adapt them to the machine with an [override file](#adapting-a-deployment-to-a-machine).

| Variable                  | Default | What                                          |
| ------------------------- | ------- | --------------------------------------------- |
| `MAX_ACTIVE_JOBS`         | `20`    | Pending or running jobs before it answers 503 |
| `PREDICTION_SOFT_TIMEOUT` | `3600`  | Seconds a job may run before it fails         |
| `PREDICTION_HARD_TIMEOUT` | `3900`  | Seconds after which its worker kills it       |
| `AMRFINDERPLUS_THREADS`   | `4`     | Threads of AMRFinderPlus                      |

### Tests

The tests run in the image of the service.

```bash
cd model-service
docker compose build model-api
docker run --rm -u root -v "$PWD:/src" -w /src model-service-model-api sh -c "pip install -r requirements-dev.txt && python -m pytest"
```

## Mock of the Bio Service

The mock has the same API as the bio service and answers at once with example results, so Cocos can be developed without the Bakta database or long jobs. A request can ask for a behaviour with `?behavior=`, and otherwise the mock uses `MOCK_DEFAULT_BEHAVIOR`.

| Behaviour        | What the job does                                             |
| ---------------- | ------------------------------------------------------------- |
| `success`        | Succeeds (default)                                            |
| `slow`           | Succeeds after `MOCK_DEFAULT_DURATION` seconds (2 by default) |
| `fail`           | Fails because a tool could not process the input              |
| `fail_resources` | Fails because it ran out of time or memory                    |
| `busy`           | The service answers that it is busy (HTTP 503)                |
| `invalid`        | Succeeds, but its result file is invalid                      |

Both variables can be set with an [override file](#adapting-a-deployment-to-a-machine).

## License

Free software under the [GNU Affero General Public License v3](LICENSE).

The third-party tools the services run keep their own licenses. The model service image also includes data of [CARD](https://card.mcmaster.ca), which is free only for non-commercial use (see its [terms](https://card.mcmaster.ca/about)).
