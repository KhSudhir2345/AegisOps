"""
Allowlisted Kubernetes actions (Phase 5.4), implemented directly against the
Kubernetes API with the engine's least-privilege ServiceAccount:

  rollback_deployment  patch the Deployment template back to the previous
                       ReplicaSet's template (what `kubectl rollout undo` does)
  delete_pod           delete one specific unhealthy pod (ReplicaSet replaces it)
  rollout_restart      restart all pods of a Deployment (fallback for replicas)
  scale_up             raise replicas by one step within [min, max]

Each action checks its own preconditions and refuses to run when they fail.
"""

import logging
import time
from datetime import datetime, timezone

log = logging.getLogger(__name__)

REVISION = "deployment.kubernetes.io/revision"


class PreconditionFailed(Exception):
    pass


class KubeActions:

    def __init__(self, namespace, allowed_deployments, scaling=None, apps_api=None, core_api=None):
        self.namespace = namespace
        self.allowed = set(allowed_deployments)
        self.scaling = scaling or {"min_replicas": 1, "max_replicas": 5, "step": 1}
        if apps_api is None or core_api is None:
            from kubernetes import client, config
            try:
                config.load_incluster_config()
            except config.ConfigException:
                config.load_kube_config()
            apps_api, core_api = client.AppsV1Api(), client.CoreV1Api()
            self.serializer = client.ApiClient()
        else:
            self.serializer = None
        self.apps = apps_api
        self.core = core_api

    # ------------------------------------------------------------------
    # read helpers
    # ------------------------------------------------------------------

    def _check_allowed(self, name):
        if name not in self.allowed:
            raise PreconditionFailed(f"deployment {name} is not allowlisted")

    def get_deployment(self, name):
        self._check_allowed(name)
        return self.apps.read_namespaced_deployment(name, self.namespace)

    def _owned_replicasets(self, deployment):
        selector = ",".join(f"{k}={v}" for k, v in deployment.spec.selector.match_labels.items())
        items = self.apps.list_namespaced_replica_set(self.namespace, label_selector=selector).items
        uid = deployment.metadata.uid
        return [rs for rs in items if any(o.uid == uid for o in (rs.metadata.owner_references or []))]

    @staticmethod
    def _image(template):
        return ",".join(c.image for c in template.spec.containers)

    def deployment_status(self, name):
        d = self.get_deployment(name)
        st = d.status
        return {
            "replicas": d.spec.replicas,
            "updated": st.updated_replicas or 0,
            "ready": st.ready_replicas or 0,
            "available": st.available_replicas or 0,
            "total": st.replicas or 0,
            "generation": d.metadata.generation,
            "observed_generation": st.observed_generation or 0,
            "revision": (d.metadata.annotations or {}).get(REVISION),
            "image": self._image(d.spec.template),
        }

    def wait_for_rollout(self, name, timeout=150, poll=2):
        deadline = time.time() + timeout
        status = None
        while time.time() < deadline:
            status = self.deployment_status(name)
            if (status["observed_generation"] >= status["generation"]
                    and status["updated"] == status["replicas"]
                    and status["ready"] == status["replicas"]
                    and status["available"] == status["replicas"]
                    and status["total"] == status["replicas"]):
                return True, status
            time.sleep(poll)
        return False, status

    def rollback_target(self, name):
        """The previous revision (what `kubectl rollout undo` would pick)."""
        deployment = self.get_deployment(name)
        current = int((deployment.metadata.annotations or {}).get(REVISION, 0))
        candidates = []
        for rs in self._owned_replicasets(deployment):
            revision = int((rs.metadata.annotations or {}).get(REVISION, 0))
            if revision < current:
                candidates.append((revision, rs))
        if not candidates:
            return deployment, current, None, None
        revision, rs = max(candidates, key=lambda item: item[0])
        return deployment, current, revision, rs

    # ------------------------------------------------------------------
    # actions
    # ------------------------------------------------------------------

    def rollback_deployment(self, name, dry_run=False, **_):
        deployment, current, revision, rs = self.rollback_target(name)
        if rs is None:
            raise PreconditionFailed(f"{name} has no previous revision to roll back to")
        template = rs.spec.template
        labels = dict(template.metadata.labels or {})
        labels.pop("pod-template-hash", None)
        template.metadata.labels = labels
        params = {
            "deployment": name,
            "from_revision": current,
            "to_revision": revision,
            "from_image": self._image(deployment.spec.template),
            "to_image": self._image(template),
        }
        if dry_run:
            return {**params, "dry_run": True}
        body = self.serializer.sanitize_for_serialization(template) if self.serializer else template
        self.apps.patch_namespaced_deployment(
            name, self.namespace,
            [{"op": "replace", "path": "/spec/template", "value": body}],
        )
        log.info("rolled back %s from revision %s to %s", name, current, revision)
        return params

    def delete_pod(self, name, pod=None, dry_run=False, **_):
        if not pod:
            raise PreconditionFailed("no target pod given")
        deployment = self.get_deployment(name)
        pods = self.core.list_namespaced_pod(self.namespace, label_selector=f"app={name}").items
        if pod not in {p.metadata.name for p in pods}:
            raise PreconditionFailed(f"pod {pod} does not belong to {name} (or no longer exists)")
        ready_others = [p for p in pods if p.metadata.name != pod and any(
            c.type == "Ready" and c.status == "True" for c in (p.status.conditions or []))]
        if not ready_others:
            # Blast radius: never remove the last serving replica.
            raise PreconditionFailed(f"refusing to delete {pod}: no other ready replica of {name}")
        params = {"deployment": name, "pod": pod, "other_ready_replicas": len(ready_others),
                  "desired_replicas": deployment.spec.replicas}
        if dry_run:
            return {**params, "dry_run": True}
        self.core.delete_namespaced_pod(pod, self.namespace)
        log.info("deleted pod %s of %s", pod, name)
        return params

    def rollout_restart(self, name, dry_run=False, **_):
        deployment = self.get_deployment(name)
        if (deployment.spec.replicas or 0) < 1:
            raise PreconditionFailed(f"{name} has no replicas")
        stamp = datetime.now(timezone.utc).isoformat()
        params = {"deployment": name, "restarted_at": stamp}
        if dry_run:
            return {**params, "dry_run": True}
        self.apps.patch_namespaced_deployment(name, self.namespace, {
            "spec": {"template": {"metadata": {"annotations": {"kubectl.kubernetes.io/restartedAt": stamp}}}}
        })
        return params

    def scale_up(self, name, dry_run=False, max_replicas=None, **_):
        deployment = self.get_deployment(name)
        current = deployment.spec.replicas or 0
        upper = min(int(max_replicas or self.scaling["max_replicas"]), self.scaling["max_replicas"])
        target = min(current + self.scaling.get("step", 1), upper)
        if target <= current:
            raise PreconditionFailed(f"{name} already at the replica cap ({current}/{upper})")
        params = {"deployment": name, "from_replicas": current, "to_replicas": target, "max_replicas": upper}
        if dry_run:
            return {**params, "dry_run": True}
        self.apps.patch_namespaced_deployment_scale(name, self.namespace, {"spec": {"replicas": target}})
        return params

    def execute(self, action, **kwargs):
        if action not in ("rollback_deployment", "delete_pod", "rollout_restart", "scale_up"):
            raise PreconditionFailed(f"action {action} is not allowlisted")
        return getattr(self, action)(**kwargs)
