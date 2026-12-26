"""Adapter factory and public compatibility imports."""
from .adapters.alpha_assets import ALPHA_WEIGHT
from .adapters.contract import DecisionBackend
from .adapters.mcp import McpDecisionBackend
from .adapters.profiles import ALPHA_NAMES, checkpoint_name
from .adapters.siracusa_assets import WEIGHT as SIRACUSA_WEIGHT
from .core.errors import Stop


def resolve_policy(path, models):
    """Redirect only known pre-migration paths, without rewriting saved matches."""
    path = path.resolve()
    # Updates preserve config.yaml and saved games, and may leave old weights in place.
    if path == models.resolve() / "alpha-ark/econ-v0.3.0":
        return path.with_name(ALPHA_WEIGHT)
    return path


def default_policy(paths):
    bundled = paths.models / "alpha-ark" / ALPHA_WEIGHT
    return bundled.resolve() if bundled.is_file() else resolve_policy(paths.fallback_policy, paths.models)


def checkpoint_backend(path):
    if path is None:
        from .config import settings
        path = default_policy(settings("paths"))
    if checkpoint_name(path) == SIRACUSA_WEIGHT:
        from .adapters.siracusa import SiracusaBackend, SiracusaPolicy
        return SiracusaBackend(SiracusaPolicy(path))
    if checkpoint_name(path) not in ALPHA_NAMES:
        raise Stop(f"不支持的模型 {path}。旧模型（Lifted、复奏、R4、Strong）已移除，请在 live.policy 中改用 AlphaArk。")
    from .adapters.alpha import AlphaBackend, AlphaPolicy
    return AlphaBackend(AlphaPolicy(path))


def create_decision_backend(*, backend: str, mcp_handler=None, mcp_command: str | None = None,
                            mcp_url: str | None = None, mcp_tool: str = "decide_action",
                            endpoint_url: str | None = None,
                            endpoint_model: str | None = None,
                            endpoint_key_env: str | None = None,
                            endpoint_format: str = "openai") -> DecisionBackend:
    if backend == "endpoint":
        from .adapters.endpoint import EndpointDecisionBackend
        return EndpointDecisionBackend(endpoint_url, endpoint_model, api_format=endpoint_format,
                                       key_env=endpoint_key_env)
    return McpDecisionBackend(mcp_handler, command=mcp_command, url=mcp_url, tool=mcp_tool)
