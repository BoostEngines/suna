import asyncio
import os
from dataclasses import dataclass
from typing import Optional

from daytona_sdk import AsyncDaytona, DaytonaConfig, CreateSandboxFromSnapshotParams, AsyncSandbox, SessionExecuteRequest, Resources, SandboxState
from dotenv import load_dotenv
from core.utils.logger import logger
from core.utils.config import config
from core.utils.config import Configuration

load_dotenv()

# logger.debug("Initializing Daytona sandbox configuration")
daytona_config = DaytonaConfig(
    api_key=config.DAYTONA_API_KEY,
    api_url=config.DAYTONA_SERVER_URL, 
    target=config.DAYTONA_TARGET,
)

if daytona_config.api_key:
    logger.debug("Daytona sandbox configured successfully")
else:
    logger.warning("No Daytona API key found in environment variables")

if daytona_config.api_url:
    logger.debug(f"Daytona API URL set to: {daytona_config.api_url}")
else:
    logger.warning("No Daytona API URL found in environment variables")

if daytona_config.target:
    logger.debug(f"Daytona target set to: {daytona_config.target}")
else:
    logger.warning("No Daytona target found in environment variables")

daytona = AsyncDaytona(daytona_config)


@dataclass
class LocalExecResult:
    exit_code: int
    result: str


class LocalProcess:
    async def exec(self, command: str, timeout: int = 30, env: Optional[dict] = None) -> LocalExecResult:
        """Execute a command locally (for local sandbox mode)."""
        merged_env = os.environ.copy()
        if env:
            merged_env.update(env)

        proc = await asyncio.create_subprocess_shell(
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=merged_env,
        )

        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            stdout, stderr = await proc.communicate()
            return LocalExecResult(exit_code=1, result=f"Command timed out after {timeout}s: {command}\n{stderr.decode(errors='ignore')}")

        output = ""
        if stdout:
            output += stdout.decode(errors="ignore")
        if stderr:
            output += stderr.decode(errors="ignore")
        return LocalExecResult(exit_code=proc.returncode or 0, result=output)


class LocalSandbox:
    """Lightweight stand-in for Daytona sandbox when running locally."""

    def __init__(self, compose_file: str, service: str):
        self.compose_file = compose_file
        self.service = service
        self.process = LocalProcess()
        self.id = "local"

    async def ensure_running(self):
        """Ensure the local sandbox container is up."""
        ps_cmd = f"docker compose -f \"{self.compose_file}\" ps -q {self.service}"
        ps_result = await self.process.exec(ps_cmd, timeout=15)
        if ps_result.exit_code == 0 and ps_result.result.strip():
            return

        up_cmd = f"docker compose -f \"{self.compose_file}\" up -d {self.service}"
        up_result = await self.process.exec(up_cmd, timeout=120)
        if up_result.exit_code != 0:
            raise RuntimeError(f"Failed to start local sandbox container: {up_result.result}")


_local_sandbox: Optional[LocalSandbox] = None
_local_lock = asyncio.Lock()


async def get_local_sandbox() -> LocalSandbox:
    """Return a LocalSandbox instance, starting the container if needed."""
    global _local_sandbox
    async with _local_lock:
        if _local_sandbox is None:
            compose_file = (
                config.LOCAL_SANDBOX_COMPOSE_FILE
                or os.path.join(os.path.dirname(__file__), "docker", "docker-compose.yml")
            )
            service = config.LOCAL_SANDBOX_SERVICE or "kortix-suna"
            _local_sandbox = LocalSandbox(compose_file=compose_file, service=service)
            logger.info(f"Initialized local sandbox (compose: {compose_file}, service: {service})")

        await _local_sandbox.ensure_running()
        return _local_sandbox

async def get_or_start_sandbox(sandbox_id: str) -> AsyncSandbox:
    """Retrieve a sandbox by ID, check its state, and start it if needed."""

    if getattr(config, "SANDBOX_MODE", "daytona").lower() == "local":
        return await get_local_sandbox()
    
    logger.info(f"Getting or starting sandbox with ID: {sandbox_id}")

    try:
        sandbox = await daytona.get(sandbox_id)
        
        # Check if sandbox needs to be started
        if sandbox.state in [SandboxState.ARCHIVED, SandboxState.STOPPED, SandboxState.ARCHIVING]:
            logger.info(f"Sandbox is in {sandbox.state} state. Starting...")
            try:
                await daytona.start(sandbox)
                
                # Wait for sandbox to reach STARTED state
                for _ in range(30):
                    await asyncio.sleep(1)
                    sandbox = await daytona.get(sandbox_id)
                    if sandbox.state == SandboxState.STARTED:
                        break
                
                # Start supervisord in a session when restarting
                await start_supervisord_session(sandbox)
            except Exception as e:
                logger.error(f"Error starting sandbox: {e}")
                raise e
        
        logger.info(f"Sandbox {sandbox_id} is ready")
        return sandbox
        
    except Exception as e:
        logger.error(f"Error retrieving or starting sandbox: {str(e)}")
        raise e

async def start_supervisord_session(sandbox: AsyncSandbox):
    """Start supervisord in a session."""
    session_id = "supervisord-session"
    try:
        await sandbox.process.create_session(session_id)
        await sandbox.process.execute_session_command(session_id, SessionExecuteRequest(
            command="exec /usr/bin/supervisord -n -c /etc/supervisor/conf.d/supervisord.conf",
            var_async=True
        ))
        logger.info("Supervisord started successfully")
    except Exception as e:
        # Don't fail if supervisord already running
        logger.warning(f"Could not start supervisord: {str(e)}")

async def create_sandbox(password: str, project_id: str = None) -> AsyncSandbox:
    """Create a new sandbox with all required services configured and running."""

    if getattr(config, "SANDBOX_MODE", "daytona").lower() == "local":
        return await get_local_sandbox()
    
    logger.info("Creating new Daytona sandbox environment")
    # logger.debug("Configuring sandbox with snapshot and environment variables")
    
    labels = None
    if project_id:
        # logger.debug(f"Using sandbox_id as label: {project_id}")
        labels = {'id': project_id}
        
    params = CreateSandboxFromSnapshotParams(
        snapshot=Configuration.SANDBOX_SNAPSHOT_NAME,
        public=True,
        labels=labels,
        env_vars={
            "CHROME_PERSISTENT_SESSION": "true",
            "RESOLUTION": "1048x768x24",
            "RESOLUTION_WIDTH": "1048",
            "RESOLUTION_HEIGHT": "768",
            "VNC_PASSWORD": password,
            "ANONYMIZED_TELEMETRY": "false",
            "CHROME_PATH": "",
            "CHROME_USER_DATA": "",
            "CHROME_DEBUGGING_PORT": "9222",
            "CHROME_DEBUGGING_HOST": "localhost",
            "CHROME_CDP": ""
        },
        # resources=Resources(
        #     cpu=2,
        #     memory=4,
        #     disk=5,
        # ),
        auto_stop_interval=15,
        auto_archive_interval=30,
    )
    
    # Create the sandbox
    sandbox = await daytona.create(params)
    logger.info(f"Sandbox created with ID: {sandbox.id}")
    
    # Start supervisord in a session for new sandbox
    await start_supervisord_session(sandbox)
    
    logger.info(f"Sandbox environment successfully initialized")
    return sandbox

async def delete_sandbox(sandbox_id: str) -> bool:
    """Delete a sandbox by its ID."""

    if getattr(config, "SANDBOX_MODE", "daytona").lower() == "local":
        logger.info("Local sandbox mode: delete is a no-op.")
        return True

    logger.info(f"Deleting sandbox with ID: {sandbox_id}")

    try:
        # Get the sandbox
        sandbox = await daytona.get(sandbox_id)
        
        # Delete the sandbox
        await daytona.delete(sandbox)
        
        logger.info(f"Successfully deleted sandbox {sandbox_id}")
        return True
    except Exception as e:
        logger.error(f"Error deleting sandbox {sandbox_id}: {str(e)}")
        raise e
