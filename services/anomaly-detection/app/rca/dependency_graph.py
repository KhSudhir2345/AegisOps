"""Config-driven service dependency map (Phase 4.1)."""

from collections import defaultdict


class DependencyGraph:

    def __init__(self, dependencies, services=None):
        self.edges = defaultdict(dict)       # caller -> {callee: propagates_failure}
        self.services = set(services or [])
        for caller, callees in (dependencies or {}).items():
            self.services.add(caller)
            for item in callees or []:
                if isinstance(item, str):
                    callee, propagates = item, True
                else:
                    callee, propagates = item["service"], item.get("propagates_failure", True)
                self.edges[caller][callee] = propagates
                self.services.add(callee)

    def downstream_of(self, service, propagating_only=False):
        return [c for c, p in self.edges.get(service, {}).items() if p or not propagating_only]

    def upstream_of(self, service, propagating_only=False):
        return [caller for caller, callees in self.edges.items()
                if service in callees and (callees[service] or not propagating_only)]

    def is_leaf(self, service):
        return not self.edges.get(service)

    def all_downstream(self, service, propagating_only=False):
        seen, stack = set(), [service]
        while stack:
            for callee in self.downstream_of(stack.pop(), propagating_only):
                if callee not in seen:
                    seen.add(callee)
                    stack.append(callee)
        return seen

    def connected(self, a, b):
        """True when one service can (transitively) affect the other."""
        return a == b or b in self.all_downstream(a) or a in self.all_downstream(b)

    def depth(self, service):
        """Longest call path from any entry point (gateway = 0)."""
        memo = {}

        def visit(node, trail):
            if node in memo:
                return memo[node]
            callers = [c for c in self.upstream_of(node) if c not in trail]
            memo[node] = 0 if not callers else 1 + max(visit(c, trail | {node}) for c in callers)
            return memo[node]

        return visit(service, frozenset())

    def as_dict(self):
        return {caller: [{"service": c, "propagates_failure": p} for c, p in callees.items()]
                for caller, callees in self.edges.items()}
