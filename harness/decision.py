"""Adapter factory and public compatibility imports."""
from .adapters import LIFTED_WEIGHT, MODEL_DIRS, STRONG_WEIGHT
from .adapters.alpha_assets import ALPHA_WEIGHT
from .adapters.contract import DecisionBackend
from .adapters.mcp import McpDecisionBackend
from .adapters.profiles import ALPHA_NAMES, FUZOU_HASHES, checkpoint_name
from .core.errors import Stop


def __getattr__(name):
    if name == "LocalPolicyBackend":
        from .adapters.local.backend import LocalPolicyBackend
        return LocalPolicyBackend
    raise AttributeError(name)


def _checkpoint_types(path):
    if checkpoint_name(path) in (LIFTED_WEIGHT, *FUZOU_HASHES):
        from .adapters.lifted import LiftedBackend, LiftedPolicy
        return LiftedPolicy, LiftedBackend
    if path.name in ALPHA_NAMES:
        from .adapters.alpha import AlphaPolicy, AlphaBackend
        return AlphaPolicy, AlphaBackend
    if path.name == STRONG_WEIGHT:
        from .adapters.strong import StrongPolicy, StrongBackend
        return StrongPolicy, StrongBackend
    from .adapters.local.backend import LocalPolicyBackend
    from .adapters.local.policy import Policy
    return Policy, LocalPolicyBackend


def live_policy(path):
    policy_type, _ = _checkpoint_types(path)
    return policy_type(path)


def resolve_policy(path, models):
    """Redirect only known pre-migration paths, without rewriting saved matches."""
    path = path.resolve()
    root = models.resolve()
    # Updates preserve config.yaml and saved games, and may leave old weights in place.
    if path == root / "alpha-ark/econ-v0.3.0":
        return path.with_name(ALPHA_WEIGHT)
    if path.is_file() or path.name not in MODEL_DIRS:
        return path
    if path.parent == root or (path.name == LIFTED_WEIGHT and path.parent == root / "arkguardrl"):
        return root / MODEL_DIRS[path.name] / path.name
    return path


def default_policy(paths, *, multi=False):
    for name, directory in MODEL_DIRS.items():
        if multi and name == LIFTED_WEIGHT:
            continue
        for candidate in (paths.models / directory / name, paths.models / name):
            if candidate.is_file():
                return candidate.resolve()
    return resolve_policy(paths.fallback_policy, paths.models)


def checkpoint_backend(path):
    if path is None:
        from .config import settings
        path = default_policy(settings("paths"))
    policy_type, adapter_type = _checkpoint_types(path)
    return adapter_type(policy_type(path))


def create_decision_backend(policy=None, *, backend: str = "local",
                            mcp_handler=None, mcp_command: str | None = None,
                            mcp_url: str | None = None, mcp_tool: str = "decide_action",
                            newsim: bool = False, endpoint_url: str | None = None,
                            endpoint_model: str | None = None,
                            endpoint_key_env: str | None = None,
                            endpoint_format: str = "openai") -> DecisionBackend:
    if backend == "endpoint":
        from .adapters.endpoint import EndpointDecisionBackend
        return EndpointDecisionBackend(endpoint_url, endpoint_model, api_format=endpoint_format,
                                       key_env=endpoint_key_env, newsim=newsim)
    if backend == "mcp":
        return McpDecisionBackend(mcp_handler, command=mcp_command, url=mcp_url,
                                  tool=mcp_tool, newsim=newsim)
    if policy is None:
        raise Stop("Local policy backend requires a Policy checkpoint")
    name = checkpoint_name(getattr(policy, "checkpoint", None))
    if name in ALPHA_NAMES:
        from .adapters.alpha import AlphaBackend
        return AlphaBackend(policy)
    if name == STRONG_WEIGHT:
        from .adapters.strong import StrongBackend
        return StrongBackend(policy)
    if name in (LIFTED_WEIGHT, *FUZOU_HASHES):
        from .adapters.lifted import LiftedBackend
        return LiftedBackend(policy)
    from .adapters.local.backend import LocalPolicyBackend
    return LocalPolicyBackend(policy)
