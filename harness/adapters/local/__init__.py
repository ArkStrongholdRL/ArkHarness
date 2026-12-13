"""Local PPO and R4 inference. Keep checkpoint tools independent of the live backend."""


def __getattr__(name):
    if name == "LocalPolicyBackend":
        from .backend import LocalPolicyBackend
        return LocalPolicyBackend
    raise AttributeError(name)
