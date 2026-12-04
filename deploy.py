#!/usr/bin/env python3
"""
Deploy Cocos application with Docker Compose.
Manages bio-service, mock bio-service, model service and web service stacks.

Usage:
    python deploy.py [--no-build] [--mock] [--expose-api] [--prod] [--down]
    python deploy.py --download-bakta-db {light,full}

Options:
    --no-build    Skip rebuilding images
    --mock        Use the mock bio-service instead of the real bio-service
    --expose-api  Also publish the real bio-service API on localhost:8000 (e.g. for test.http)
                  and the model service API on localhost:8002
    --prod        Deploy the production stack of Cocos instead of the development one
    --down        Stop and remove all Cocos containers
    --download-bakta-db
                  Download the light or the full Bakta database of the bio service
"""

# Annotations such as Path | None are not evaluated, so it also runs with Python 3.9
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path


def local_overrides(compose_file: Path) -> tuple[Path, ...]:
    """
    The local adjustments of a compose file, if they exist: docker-compose.override.yml next to
    docker-compose.yml, or docker-compose.prod.override.yml next to docker-compose.prod.yml.
    Git ignores them, so each machine keeps its own (resources, cgroup, user...).
    """
    override = compose_file.with_name(f"{compose_file.stem}.override.yml")
    return (override,) if override.exists() else ()


class DockerDeployer:
    """Manages Docker deployment for Cocos services."""

    NETWORK_NAME = "cocos-network"

    BIO_SERVICE_PROJECT = "bio-service"
    MOCK_BIO_SERVICE_PROJECT = "mock-bio-service"
    MODEL_SERVICE_PROJECT = "model-service"
    WEB_SERVICE_PROJECT = "cocos-dev"
    PROD_WEB_SERVICE_PROJECT = "cocos-prod"

    # The Bakta databases the bio service can use (BAKTA_DB_TYPE); the first one is the default
    BAKTA_DB_TYPES = ("light", "full")

    def __init__(self, project_root: Path):
        self.project_root = Path(project_root)

        self.bio_service_dir = self.project_root / "bio-service"
        self.bio_service_image = f"{self.BIO_SERVICE_PROJECT}-bio-assembly-api"

        self.web_service_dir = (
            self.project_root
            / "cocos"
            / "docker"
        )

        self.prod_compose_file = self.web_service_dir / "docker-compose.prod.yml"
        self.prod_env_file = self.project_root / "cocos" / ".env.prod"
        self.setup_prod_script = self.project_root / "cocos" / "scripts" / "setup_prod.py"

        self.mock_bio_service_dir = (
            self.project_root
            / "mock-bio-service"
        )

        self.model_service_dir = self.project_root / "model-service"

    def validate_setup(self, mock: bool = False, prod: bool = False) -> bool:
        """Validate project structure and prerequisites."""
        print("Validating setup...")

        if not shutil.which("docker"):
            print("Docker is not installed or not in PATH")
            return False

        dirs = {
            "Web Service": self.web_service_dir,
            "Model Service": self.model_service_dir,
        }

        if mock:
            dirs["Mock Bio Service"] = self.mock_bio_service_dir
        else:
            dirs["Bio Service"] = self.bio_service_dir

        for name, path in dirs.items():
            docker_compose_file = path / "docker-compose.yml"

            if not docker_compose_file.exists():
                print(
                    f"{name} docker-compose.yml not found at "
                    f"{docker_compose_file}"
                )
                return False

            print(f"{name} found at {path}")

        if prod and not self.prod_compose_file.exists():
            print(f"docker-compose.prod.yml not found at {self.prod_compose_file}")
            return False

        return True

    def check_prod_env(self) -> bool:
        """Prepare and check .env.prod with the setup script of Cocos, which says what is missing."""
        print("\nChecking .env.prod...")
        result = subprocess.run(
            [sys.executable, str(self.setup_prod_script), "--check-only"],
            check=False,
        )
        return result.returncode == 0

    def bakta_db_type(self) -> str:
        """The BAKTA_DB_TYPE the bio service will use: from the environment, or its .env, like Compose."""
        if os.getenv("BAKTA_DB_TYPE"):
            return os.environ["BAKTA_DB_TYPE"]
        env_file = self.bio_service_dir / ".env"
        if env_file.exists():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                name, _, value = line.partition("=")
                if name.strip() == "BAKTA_DB_TYPE" and value.strip():
                    return value.strip()
        return self.BAKTA_DB_TYPES[0]

    def bakta_db_dir(self, db_type: str) -> Path:
        """The folder of a Bakta database, which the compose file of the bio service mounts."""
        return self.bio_service_dir / "data" / f"db-{db_type}"

    def check_bakta_db(self) -> None:
        """Warn, before deploying the bio service, if the Bakta database it will use is not there."""
        db_type = self.bakta_db_type()
        if (self.bakta_db_dir(db_type) / "version.json").exists():
            print(f"\nBakta database: {db_type}")
            return
        print(
            f"\nWarning: the {db_type} Bakta database is not in {self.bakta_db_dir(db_type)}, "
            "so annotations will fail.\n"
            f"Download it with: python deploy.py --download-bakta-db {db_type}"
        )

    def download_bakta_db(self, db_type: str) -> bool:
        """
        Download a Bakta database with Bakta itself, inside the image of the bio service.

        It is downloaded to a temporary folder and only then renamed, so a download that is cut
        never leaves half a database where the service looks for it.
        """
        target = self.bakta_db_dir(db_type)
        if target.exists():
            print(f"The {db_type} Bakta database is already in {target}; remove that folder to download it again")
            return True

        compose_file = self.bio_service_dir / "docker-compose.yml"
        image_exists = subprocess.run(
            ["docker", "image", "inspect", self.bio_service_image],
            capture_output=True,
            check=False,
        ).returncode == 0
        if not image_exists and self.run_docker(
            ["docker", "compose", "-f", str(compose_file), "-p", self.BIO_SERVICE_PROJECT,
             "build", "bio-assembly-api"]
        ) != 0:
            print("Failed to build the image of the bio service")
            return False

        download_dir = target.parent / f"download-{db_type}"
        shutil.rmtree(download_dir, ignore_errors=True)  # what a cut download left
        download_dir.mkdir(parents=True)

        # Bakta names the folder of the full database just "db"
        db_name = "db-light" if db_type == "light" else "db"
        docker_run = ["docker", "run", "--rm", "-v", f"{download_dir}:/data/download", self.bio_service_image]

        print(f"\nDownloading the {db_type} Bakta database (this can take a long time)...")
        if self.run_docker(
            [*docker_run, "bakta_db", "download", "--output", "/data/download", "--type", db_type]
        ) != 0 and not self.index_amrfinderplus_db(download_dir / db_name):
            print(f"Failed to download the {db_type} Bakta database")
            return False

        (download_dir / db_name).rename(target)
        shutil.rmtree(download_dir, ignore_errors=True)
        print(f"The {db_type} Bakta database is in {target}")
        return True

    def index_amrfinderplus_db(self, db_dir: Path) -> bool:
        """
        Index again the AMRFinderPlus database inside a downloaded Bakta database.

        The last step of `bakta_db download` updates that database, and on Docker Desktop for Windows
        its indexing (makeblastdb) fails with an LMDB error unless the folder of the new version is
        itself the mounted folder. False if the Bakta database was not even downloaded.
        """
        amrfinderplus_dir = db_dir / "amrfinderplus-db"
        if not (db_dir / "version.json").exists() or not amrfinderplus_dir.is_dir():
            return False
        # "latest" is a Linux link, which Windows cannot even look at
        versions = sorted(path for path in amrfinderplus_dir.iterdir() if path.name != "latest" and path.is_dir())
        if not versions:
            return False
        print(f"\nIndexing the AMRFinderPlus database {versions[-1].name} again...")
        return self.run_docker(
            ["docker", "run", "--rm", "-v", f"{versions[-1]}:/amrfinderplus-db", self.bio_service_image,
             "amrfinder_index", "/amrfinderplus-db/"]
        ) == 0

    def run_docker(self, cmd: list[str]) -> int:
        """Execute a Docker command."""
        print(f"Execute {' '.join(cmd)}")

        try:
            return subprocess.run(
                cmd,
                check=False,
            ).returncode
        except FileNotFoundError as e:
            print(f"Command failed: {e}")
            return 1

    def ensure_network(self) -> bool:
        """Create Docker network if it doesn't exist."""
        print(f"\nChecking network '{self.NETWORK_NAME}'...")

        result = subprocess.run(
            [
                "docker",
                "network",
                "inspect",
                self.NETWORK_NAME,
            ],
            capture_output=True,
            check=False,
        )

        if result.returncode == 0:
            print(
                f"Network '{self.NETWORK_NAME}' already exists"
            )
            return True

        print(
            f"Creating Docker network '{self.NETWORK_NAME}'..."
        )

        if self.run_docker(
            [
                "docker",
                "network",
                "create",
                self.NETWORK_NAME,
            ]
        ) != 0:
            print(
                f"Failed to create network "
                f"'{self.NETWORK_NAME}'"
            )
            return False

        print("Network created successfully")
        return True

    def deploy_service(
        self,
        name: str,
        compose_file: Path,
        project: str,
        build: bool = True,
        override_files: tuple[Path, ...] = (),
        env_file: Path | None = None,
    ) -> bool:
        """Deploy a Docker Compose service, with the override files and the local ones on top of its compose file."""
        print(f"\nDeploying {name}...")

        for file in (compose_file, *override_files):
            if not file.exists():
                print(
                    f"{file.name} not found at "
                    f"{file}"
                )
                return False

        cmd = ["docker", "compose"]

        if env_file:
            cmd += ["--env-file", str(env_file)]

        for file in (compose_file, *override_files, *local_overrides(compose_file)):
            cmd += ["-f", str(file)]

        cmd += [
            "-p",
            project,
            "up",
            "-d",
        ]

        if build:
            cmd.append("--build")

        if self.run_docker(cmd) != 0:
            print(f"Failed to deploy {name}")
            return False

        print(f"{name} deployed successfully")
        return True

    def stop_project(
        self,
        project: str,
        compose_file: Path,
        env_file: Path | None = None,
    ) -> bool:
        """
        Stop and remove a Docker Compose project.

        Returns True if the project was stopped successfully or
        if its compose file (or its env file, without which it never ran) does not exist.
        """
        if not compose_file.exists():
            print(
                f"Skipping {project}: "
                f"compose file not found"
            )
            return True

        if env_file and not env_file.exists():
            print(f"Skipping {project}: {env_file.name} not found")
            return True

        print(f"Stopping {project}...")

        result = self.run_docker(
            [
                "docker",
                "compose",
                *(["--env-file", str(env_file)] if env_file else []),
                *(arg for file in (compose_file, *local_overrides(compose_file))
                  for arg in ("-f", str(file))),
                "-p",
                project,
                "down",
            ]
        )

        if result != 0:
            print(
                f"Warning: Failed to stop {project}"
            )
            return False

        print(f"{project} stopped")
        return True

    def stop_bio_service(self, mock: bool) -> bool:
        """
        Stop the bio-service that should not be running.

        When using the mock, stop the real bio-service.
        When using the real service, stop the mock.
        """
        if mock:
            print(
                "\nCleaning up real bio-service "
                "before starting mock..."
            )

            return self.stop_project(
                self.BIO_SERVICE_PROJECT,
                self.bio_service_dir
                / "docker-compose.yml",
            )

        print(
            "\nCleaning up mock bio-service "
            "before starting real service..."
        )

        return self.stop_project(
            self.MOCK_BIO_SERVICE_PROJECT,
            self.mock_bio_service_dir
            / "docker-compose.yml",
        )

    def stop_services(self) -> bool:
        """Stop and remove all Cocos services."""
        print("\nStopping services...")

        services = [
            (
                self.BIO_SERVICE_PROJECT,
                self.bio_service_dir
                / "docker-compose.yml",
            ),
            (
                self.MOCK_BIO_SERVICE_PROJECT,
                self.mock_bio_service_dir
                / "docker-compose.yml",
            ),
            (
                self.MODEL_SERVICE_PROJECT,
                self.model_service_dir
                / "docker-compose.yml",
            ),
            (
                self.WEB_SERVICE_PROJECT,
                self.web_service_dir
                / "docker-compose.yml",
            ),
        ]

        all_ok = True

        for project, compose_file in services:
            if not self.stop_project(
                project,
                compose_file,
            ):
                all_ok = False

        if not self.stop_project(
            self.PROD_WEB_SERVICE_PROJECT,
            self.prod_compose_file,
            env_file=self.prod_env_file,
        ):
            all_ok = False

        return all_ok

    def deploy(
        self,
        build: bool = True,
        mock: bool = False,
        expose_api: bool = False,
        prod: bool = False,
    ) -> bool:
        """
        Deploy Cocos services. With expose_api, the APIs of the real bio-service and of the model
        service are also published on localhost; with prod, the production stack of Cocos is deployed instead of the development one.
        """

        if not self.validate_setup(mock=mock, prod=prod):
            return False

        if prod and not self.check_prod_env():
            return False

        if not self.ensure_network():
            return False

        # -----------------------------------------------------
        # Clean up the opposite bio-service
        # -----------------------------------------------------

        if not self.stop_bio_service(mock=mock):
            print(
                "Failed to clean up the previous "
                "bio-service"
            )
            return False

        # -----------------------------------------------------
        # Deploy selected bio-service
        # -----------------------------------------------------

        if mock:
            print("\nUsing MOCK bio-service")

            if not self.deploy_service(
                "Mock Bio Service",
                self.mock_bio_service_dir
                / "docker-compose.yml",
                self.MOCK_BIO_SERVICE_PROJECT,
                build=build,
            ):
                return False

        else:
            print("\nUsing REAL bio-service")
            self.check_bakta_db()

            if not self.deploy_service(
                "Bio Service",
                self.bio_service_dir
                / "docker-compose.yml",
                self.BIO_SERVICE_PROJECT,
                build=build,
                override_files=(
                    (self.bio_service_dir / "docker-compose.dev.yml",)
                    if expose_api else ()
                ),
            ):
                return False

        # -----------------------------------------------------
        # Deploy model service (the same with the mock: its tools are light)
        # -----------------------------------------------------

        if not self.deploy_service(
            "Model Service",
            self.model_service_dir / "docker-compose.yml",
            self.MODEL_SERVICE_PROJECT,
            build=build,
            override_files=(
                (self.model_service_dir / "docker-compose.dev.yml",)
                if expose_api else ()
            ),
        ):
            return False

        # -----------------------------------------------------
        # Deploy web service
        # -----------------------------------------------------

        if prod:
            return self.deploy_service(
                "Web Service (production)",
                self.prod_compose_file,
                self.PROD_WEB_SERVICE_PROJECT,
                build=build,
                env_file=self.prod_env_file,
            )

        if not self.deploy_service(
            "Web Service",
            self.web_service_dir
            / "docker-compose.yml",
            self.WEB_SERVICE_PROJECT,
            build=build,
        ):
            return False

        return True


def main():
    """Main entry point."""

    parser = argparse.ArgumentParser(
        description=(
            "Deploy Cocos application with Docker Compose"
        )
    )

    parser.add_argument(
        "--no-build",
        action="store_true",
        help="Skip rebuilding images",
    )

    parser.add_argument(
        "--mock",
        action="store_true",
        help=(
            "Use the mock bio-service instead of "
            "the real bio-service"
        ),
    )

    parser.add_argument(
        "--expose-api",
        action="store_true",
        help=(
            "Also publish the real bio-service API on "
            "localhost:8000 (e.g. for test.http) and the "
            "model service API on localhost:8002"
        ),
    )

    parser.add_argument(
        "--prod",
        action="store_true",
        help=(
            "Deploy the production stack of Cocos "
            "instead of the development one"
        ),
    )

    parser.add_argument(
        "--down",
        action="store_true",
        help=(
            "Stop and remove all Cocos containers"
        ),
    )

    parser.add_argument(
        "--download-bakta-db",
        choices=DockerDeployer.BAKTA_DB_TYPES,
        help=(
            "Download the light or the full Bakta database "
            "of the bio service, and do nothing else"
        ),
    )

    args = parser.parse_args()

    if args.prod and (args.mock or args.expose_api):
        parser.error("--prod uses the real bio-service and does not publish its API")

    # The bio service, the model service and the development stack of Cocos mount folders of this
    # machine, so they run as the user who runs this script (except root), unless COCOS_UID and
    # COCOS_GID are already set. Without getuid (Windows), the compose files use 1000.
    if hasattr(os, "getuid") and os.getuid() != 0:
        os.environ.setdefault("COCOS_UID", str(os.getuid()))
        os.environ.setdefault("COCOS_GID", str(os.getgid()))

    project_root = Path(__file__).parent
    deployer = DockerDeployer(project_root)

    print("Cocos Docker Deployment")
    print("=" * 60)

    # ---------------------------------------------------------
    # DOWNLOAD THE BAKTA DATABASE
    # ---------------------------------------------------------

    if args.download_bakta_db:
        return 0 if deployer.download_bakta_db(args.download_bakta_db) else 1

    # ---------------------------------------------------------
    # DOWN
    # ---------------------------------------------------------

    if args.down:
        success = deployer.stop_services()

        if success:
            print(
                "\nServices stopped successfully"
            )
        else:
            print(
                "\nSome services failed to stop"
            )

        return 0 if success else 1

    # ---------------------------------------------------------
    # DEPLOY
    # ---------------------------------------------------------

    success = deployer.deploy(
        build=not args.no_build,
        mock=args.mock,
        expose_api=args.expose_api,
        prod=args.prod,
    )

    if success:
        print("\n" + "=" * 60)
        print("Deployment completed successfully!")

        print(
            "\nServices are running on the "
            f"'{deployer.NETWORK_NAME}' network:"
        )

        if args.mock:
            print(
                "  • Mock Bio Service: "
                "http://localhost:8001"
            )
        elif args.expose_api:
            print(
                "  • Bio Service API: "
                "http://localhost:8000 (only from this machine)"
            )
        else:
            print(
                "  • Bio Service API: "
                "only inside the network (http://bio-assembly-api:8000)"
            )

        if args.expose_api:
            print(
                "  • Model Service API: "
                "http://localhost:8002 (only from this machine)"
            )
        else:
            print(
                "  • Model Service API: "
                "only inside the network (http://model-api:8000)"
            )

        print(
            "  • Web Service: "
            + ("http://localhost (port 80), or its domain" if args.prod else "http://localhost:8080")
        )

        print("\nUseful commands:")

        print(
            "  • Stop all: "
            "python deploy.py --down"
        )

        print(
            "  • Deploy real bio-service: "
            "python deploy.py"
        )

        print(
            "  • Deploy mock bio-service: "
            "python deploy.py --mock"
        )

        print(
            "  • Deploy without rebuilding: "
            "python deploy.py --no-build"
        )

        print(
            "  • Mock without rebuilding: "
            "python deploy.py --mock --no-build"
        )

        print(
            "  • Deploy for production: "
            "python deploy.py --prod"
        )

        return 0

    print("\nDeployment failed")
    return 1


if __name__ == "__main__":
    sys.exit(main())