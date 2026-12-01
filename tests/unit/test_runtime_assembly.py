"""Transport-neutral dispatch and workspace binding regression tests."""
import pytest
from src.gateway.runtime import RuntimeServices


@pytest.mark.asyncio
async def test_lifecycle_rejects_a_runner_from_another_workspace(tmp_path):
    from src.gateway.runtime import runtime_lifespan
    async def forbidden(task, progress):
        pytest.fail("Wrong workspace worker must never execute")
    services = RuntimeServices(tmp_path / "first",
                               workspace_scope="project")
    wrong = tmp_path / "second"
    with pytest.raises(RuntimeError, match="different workspace"):
        async with runtime_lifespan(
                wrong, runner=services.runner, scheduler=None, audit_dependencies=lambda: {}):
            pytest.fail("A mismatched runner must not start")
    assert not wrong.exists()


def test_runtime_kernel_can_assemble_without_importing_web(tmp_path):
    import subprocess
    import sys
    script = """import sys
from src.gateway.runtime import RuntimeServices
services = RuntimeServices(sys.argv[1])
assert not any(name == 'src.web' or name.startswith('src.web.') or name == 'fastapi'
               for name in sys.modules)
"""
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], capture_output=True)
    assert result.returncode == 0, result.stderr.decode()
