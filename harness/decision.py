"""Adapter factory and public compatibility imports."""
from .adapters import LIFTED_WEIGHT, R4_WEIGHT, STRONG_WEIGHT
from .adapters.contract import DecisionBackend
from .adapters.mcp import McpDecisionBackend
from .core.errors import Stop


def __getattr__(name):
    if name == "LocalPolicyBackend":
        from .adapters.local.backend import LocalPolicyBackend
        return LocalPolicyBackend
    raise AttributeError(name)


def _checkpoint_types(path):
    if path.name == LIFTED_WEIGHT:
        from .adapters.lifted import LiftedBackend, LiftedPolicy
        return LiftedPolicy, LiftedBackend
    if path.name == STRONG_WEIGHT:
        from .adapters.strong import StrongPolicy, StrongBackend
        return StrongPolicy, StrongBackend
    from .adapters.local.backend import LocalPolicyBackend
    from .adapters.local.policy import Policy
    return Policy, LocalPolicyBackend


def live_policy(path):
    policy_type, _ = _checkpoint_types(path)
    return policy_type(path)


def default_policy(paths, *, multi=False):
    names = (R4_WEIGHT, STRONG_WEIGHT) if multi else (LIFTED_WEIGHT, R4_WEIGHT, STRONG_WEIGHT)
    for name in names:
        candidate = paths.models / name
        if candidate.is_file():
            return candidate.resolve()
    return paths.fallback_policy.resolve()


def checkpoint_backend(path):
    if path is None:
        from .config import settings
        path = default_policy(settings("paths"))
    policy_type, adapter_type = _checkpoint_types(path)
    return adapter_type(policy_type(path))


def create_decision_backend(policy=None, *, backend: str = "local",
                            mcp_handler=None, mcp_command: str | None = None,
                            mcp_url: str | None = None, mcp_tool: str = "decide_action",
                            newsim: bool = False) -> DecisionBackend:
    if backend == "mcp":
        return McpDecisionBackend(mcp_handler, command=mcp_command, url=mcp_url,
                                  tool=mcp_tool, newsim=newsim)
    if policy is None:
        raise Stop("Local policy backend requires a Policy checkpoint")
    from .adapters.strong import StrongBackend, StrongPolicy
    if isinstance(policy, StrongPolicy):
        return StrongBackend(policy)
    if getattr(getattr(policy, "checkpoint", None), "name", None) == LIFTED_WEIGHT:
        from .adapters.lifted import LiftedBackend
        return LiftedBackend(policy)
    from .adapters.local.backend import LocalPolicyBackend
    return LocalPolicyBackend(policy)
