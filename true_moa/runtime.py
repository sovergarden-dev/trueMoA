"""One set of Hermes method dispatchers per interpreter, with profile-local handlers."""

from __future__ import annotations

import functools
import sys
import threading
from collections.abc import Callable
from types import ModuleType
from typing import Any

from . import state

MOA_MODULE = "agent.moa_loop"
Handler = Callable[..., Any]
Factory = Callable[[Handler], Handler]
Binding = tuple[Any, str, Handler, Factory]


def profile_key() -> str:
    try:
        from hermes_constants import hermes_home_key
    except ImportError:
        return str(state.resolve_hermes_home().resolve())
    return str(hermes_home_key())


def _sync_alias(name: str, old: Handler, new: Handler) -> None:
    if name != "build_api_request":
        return
    loop = sys.modules.get("agent.conversation_loop")
    if loop is None:
        return
    if getattr(loop, name, None) is old:
        setattr(loop, name, new)
    params = getattr(loop, "_PHASE_PARAMS", None)
    if isinstance(params, dict):
        params.pop(old, None)
        params.pop(new, None)


class Endpoint:
    def __init__(self, owner: Any, name: str, original: Handler):
        self.owner = owner
        self.name = name
        self.original = original
        self.routes: dict[str, Handler] = {}

        @functools.wraps(original)
        def dispatch(*args: Any, **kwargs: Any) -> Any:
            return self.routes.get(profile_key(), original)(*args, **kwargs)

        self.dispatch: Any = dispatch
        self.dispatch.__true_moa_original__ = original

    def restore(self) -> None:
        if getattr(self.owner, self.name, None) is self.dispatch:
            setattr(self.owner, self.name, self.original)
        _sync_alias(self.name, self.dispatch, self.original)


class Registry:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.endpoints: dict[str, Endpoint] = {}
        self.clients: dict[object, tuple[str, str, dict[str, Factory]]] = {}

    def package(self) -> str | None:
        key = profile_key()
        with self.lock:
            for home, package, _ in reversed(self.clients.values()):
                if key == home:
                    return package
        return None

    def original(self, key: str, target: Handler) -> Handler:
        endpoint = self.endpoints.get(key)
        if endpoint and endpoint.dispatch is target:
            return endpoint.original
        return target

    def attach(self, token: object, package: str, bindings: dict[str, Binding]) -> None:
        clients = dict(self.clients)
        clients.pop(token, None)
        clients[token] = (profile_key(), package, {k: v[3] for k, v in bindings.items()})
        self._publish(clients, bindings)

    def detach(self, token: object) -> int:
        if token not in self.clients:
            return 0
        clients = dict(self.clients)
        _, _, factories = clients.pop(token)
        self._publish(clients, {})
        return len(factories)

    def _publish(self, clients: dict[object, tuple[str, str, dict[str, Factory]]], bindings: dict[str, Binding]) -> None:
        pending: dict[str, Endpoint] = {}
        routes: dict[str, dict[str, Handler]] = {}
        for home, _, factories in clients.values():
            for key, make in factories.items():
                if key not in pending:
                    endpoint = self.endpoints.get(key)
                    if key in bindings:
                        owner, name, original, _ = bindings[key]
                        if endpoint is None or endpoint.owner is not owner or getattr(owner, name) is not endpoint.dispatch:
                            endpoint = Endpoint(owner, name, original)
                    if endpoint is None:
                        raise RuntimeError(f"Missing Hermes binding for {key}")
                    pending[key] = endpoint
                    routes[key] = {}
                routes[key][home] = make(pending[key].original)

        added: list[Endpoint] = []
        try:
            for key, endpoint in pending.items():
                if self.endpoints.get(key) is not endpoint:
                    endpoint.routes = routes[key]
                    setattr(endpoint.owner, endpoint.name, endpoint.dispatch)
                    added.append(endpoint)
                    _sync_alias(endpoint.name, endpoint.original, endpoint.dispatch)
        except BaseException:
            for item in reversed(added):
                item.restore()
            raise

        for key, old in self.endpoints.items():
            if pending.get(key) is not old:
                old.restore()
                if key in pending:
                    new = pending[key]
                    _sync_alias(new.name, old.original, new.dispatch)
        for key, endpoint in pending.items():
            endpoint.routes = routes[key]
            _sync_alias(endpoint.name, endpoint.original, endpoint.dispatch)
        self.endpoints = pending
        self.clients = clients

    def active(self, token: object, key: str, owner: Any) -> bool:
        endpoint = self.endpoints.get(key)
        client = self.clients.get(token)
        if not endpoint or not client or key not in client[2] or client[0] != profile_key():
            return False
        if owner is not endpoint.owner or getattr(owner, endpoint.name, None) is not endpoint.dispatch:
            return False
        if endpoint.name == "build_api_request":
            loop = sys.modules.get("agent.conversation_loop")
            return getattr(loop, endpoint.name, endpoint.dispatch) is endpoint.dispatch
        return True


# Hermes imports this package under a distinct namespace for each profile.
_shared = sys.modules.setdefault("_true_moa_process_v1", ModuleType("_true_moa_process_v1"))
registry: Registry = vars(_shared).setdefault("registry", Registry())
