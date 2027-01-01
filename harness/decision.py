"""Adapter factory and public compatibility imports."""
from .adapters.alpha_ark_v040 import assets as alpha_v040
from .adapters.siracusa import assets as siracusa
from .adapters.alpha_ark.assets import ALPHA_MULTI, ALPHA_WEIGHT
from .adapters.contract import DecisionBackend
from .adapters.mcp.backend import McpDecisionBackend
from .adapters.profiles import ALPHA_NAMES, PROFILES, WOLF243, checkpoint_name
from .adapters.solo20.assets import SOLO20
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
    if checkpoint_name(path) == WOLF243:
        from .adapters.wolf243.backend import WolfBackend
        return WolfBackend(path)
    if checkpoint_name(path) in SOLO20:
        from .adapters.solo20.backend import Solo20Backend, Solo20Policy
        return Solo20Backend(Solo20Policy(path))
    if checkpoint_name(path) == siracusa.WEIGHT:
        from .adapters.siracusa.backend import SiracusaBackend, SiracusaPolicy
        return SiracusaBackend(SiracusaPolicy(path))
    if checkpoint_name(path) == alpha_v040.WEIGHT:
        from .adapters.alpha_ark_v040.backend import AlphaV040Backend, AlphaV040Policy
        return AlphaV040Backend(AlphaV040Policy(path))
    if checkpoint_name(path) not in ALPHA_NAMES:
        raise Stop(f"不支持的模型 {path}。旧模型（Lifted、复奏、R4、Strong）已移除，请在 live.policy 中改用 AlphaArk。")
    from .adapters.alpha_ark.backend import AlphaBackend, AlphaPolicy
    return AlphaBackend(AlphaPolicy(path))


class OpeningRouter:
    """Load both policies before matchmaking. A checkpoint always names the chosen weight."""

    def __init__(self, models):
        def load(key):
            path = models / PROFILES[key].path.removeprefix("models/")
            if not path.is_file():
                raise Stop(f"自动路由需要安装 {PROFILES[key].label}，未找到 {path}")
            return checkpoint_backend(path)

        self.primary = load(siracusa.WEIGHT)
        self.fallback = load(ALPHA_MULTI)

    def initial(self, saved_policy):
        if saved_policy is None:
            return self.fallback
        for backend in (self.primary, self.fallback):
            if backend.checkpoint_ref() == saved_policy:
                return backend
        raise Stop(f"自动路由无法恢复存档中的模型 {saved_policy}")

    def choose(self, gd, disabled, band=None):
        # Without a briefing (e.g. joining at commander selection), use the generalist.
        if (disabled is not None and siracusa.BOND not in disabled
                and siracusa.BOND not in gd.mode_inactive_bonds and gd.band_allowed(siracusa.BAND)
                and band in (None, siracusa.BAND)):
            return self.primary
        return self.fallback

    def close(self):
        self.primary.close()
        self.fallback.close()


def create_decision_backend(*, backend: str, mcp_handler=None, mcp_command: str | None = None,
                            mcp_url: str | None = None, mcp_tool: str = "decide_action",
                            endpoint_url: str | None = None,
                            endpoint_model: str | None = None,
                            endpoint_key_env: str | None = None,
                            endpoint_format: str = "openai") -> DecisionBackend:
    if backend == "endpoint":
        from .adapters.mcp.endpoint import EndpointDecisionBackend
        return EndpointDecisionBackend(endpoint_url, endpoint_model, api_format=endpoint_format,
                                       key_env=endpoint_key_env)
    return McpDecisionBackend(mcp_handler, command=mcp_command, url=mcp_url, tool=mcp_tool)
