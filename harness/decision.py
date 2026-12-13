"""Adapter factory and public compatibility imports."""
from .adapters.contract import DecisionBackend
from .adapters.mcp import McpDecisionBackend
from .ledger import Stop


def __getattr__(name):
    if name == "LocalPolicyBackend":
        from .adapters.local import LocalPolicyBackend
        return LocalPolicyBackend
    raise AttributeError(name)


def checkpoint_backend(path):
    from .strong import live_policy
    return create_decision_backend(live_policy(path))


def create_decision_backend(policy = None, *, backend: str = "local",
                            mcp_handler=None, mcp_command: str | None = None,
                            mcp_url: str | None = None, mcp_tool: str = "decide_action",
                            newsim: bool = False) -> DecisionBackend:
    if backend == "mcp":
        return McpDecisionBackend(mcp_handler, command=mcp_command, url=mcp_url,
                                  tool=mcp_tool, newsim=newsim)
    if policy is None:
        raise Stop("Local policy backend requires a Policy checkpoint")
    from .strong import StrongBackend, StrongPolicy
    if isinstance(policy, StrongPolicy):
        return StrongBackend(policy)
    from .adapters.local import LocalPolicyBackend
    return LocalPolicyBackend(policy)
