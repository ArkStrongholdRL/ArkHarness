"""Adapter factory and public compatibility imports."""
from .adapters.alpha_ark_v040 import assets as alpha_v040
from .adapters.siracusa import assets as siracusa
from .adapters.alpha_ark.assets import ALPHA_WEIGHT
from .adapters.contract import DecisionBackend
from .adapters.mcp.backend import McpDecisionBackend
from .adapters.profiles import ALPHA_NAMES, PROFILES, ROUTES, WOLF243, WOLF328, checkpoint_name, route_order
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
    if checkpoint_name(path) == WOLF328:
        from .adapters.wolf328.backend import Wolf328Backend
        return Wolf328Backend(path)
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
    """Load every installed route before matchmaking. A checkpoint always names the chosen weight.

    The first model in the player's order whose limits fit the match is used.
    """

    def __init__(self, models, order=None):
        self.backends = []
        self.locked = set()  # Commanders the account turned out not to have.
        for route in route_order(order):
            paths = [models / PROFILES[key].path.removeprefix("models/") for key in ROUTES[route]]
            found = [checkpoint_backend(path) for path in paths if path.is_file()]
            if not found:
                print(f"自动路由跳过未安装的模型 {PROFILES[ROUTES[route][0]].label.split(' · ')[0]}", flush=True)
            self.backends += found
        if not self.backends:
            raise Stop("自动路由没有可用的模型，请先安装。")
        ranges = [backend.capabilities.regulation for backend in self.backends]
        self.regulation = min(low for low, _ in ranges), max(high for _, high in ranges)

    def initial(self, saved_policy):
        if saved_policy is None:
            return next((b for b in self.backends if self.flexible(b)), self.backends[0])
        for backend in self.backends:
            if backend.checkpoint_ref() == saved_policy:
                return backend
        raise Stop(f"自动路由无法恢复存档中的模型 {saved_policy}")

    @staticmethod
    def flexible(backend):
        return len({bond for bonds in backend.profile.choices.values() for bond in bonds}) > 1

    def choose(self, gd, disabled, band=None, level=None):
        """disabled is None without a briefing, level is None in joint mode."""
        fits = []
        for backend in self.backends:
            low, high = backend.capabilities.regulation
            openings = backend.profile.openings(gd)
            bonds = {bond for key, row in openings.items() if band in (None, key) and key not in self.locked for bond in row}
            if (level is None or low <= level <= high) and bonds.difference(disabled or ()):
                fits.append(backend)
        if disabled is None:
            # A model tied to one bond may turn out to be disabled. Prefer one that can play any of them.
            fits.sort(key=lambda backend: not self.flexible(backend))
        if not fits:
            raise Stop("自动路由没有找到支持本局规程、盟约和指挥官的模型，请改用手动选择。")
        return fits[0]

    def close(self):
        for backend in self.backends:
            backend.close()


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
