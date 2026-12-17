"""Thin async Kubernetes/Kasten API client (bearer token, per-cluster TLS)."""
from __future__ import annotations

import os
import ssl
import tempfile

import httpx

CFG = "/apis/config.kio.kasten.io/v1alpha1"
ACT = "/apis/actions.kio.kasten.io/v1alpha1"
SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"


class KastenError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message


class KastenClient:
    def __init__(self, cluster: dict, token: str):
        self.ns = cluster.get("kasten_ns") or "kasten-io"
        self.name = cluster.get("name", "?")
        if cluster.get("in_cluster"):
            host = os.environ.get("KUBERNETES_SERVICE_HOST", "kubernetes.default.svc")
            port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
            self.base = f"https://{host}:{port}"
            with open(f"{SA_DIR}/token") as f:
                token = f.read().strip()
            verify: bool | ssl.SSLContext = ssl.create_default_context(cafile=f"{SA_DIR}/ca.crt")
        else:
            self.base = cluster["api_url"].rstrip("/")
            if cluster.get("verify_tls"):
                if cluster.get("ca_cert", "").strip():
                    ctx = ssl.create_default_context()
                    ctx.load_verify_locations(cadata=cluster["ca_cert"])
                    verify = ctx
                else:
                    verify = True
            else:
                verify = False
        self._client = httpx.AsyncClient(
            base_url=self.base, verify=verify, timeout=httpx.Timeout(20.0, connect=8.0),
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})

    async def close(self):
        await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        await self.close()

    # ─── raw ───────────────────────────────────────────────────────────────
    async def _req(self, method: str, path: str, **kw) -> dict:
        try:
            r = await self._client.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise KastenError(0, f"{type(e).__name__}: {e}") from e
        if r.status_code >= 400:
            try:
                msg = r.json().get("message", r.text)
            except ValueError:
                msg = r.text[:300]
            raise KastenError(r.status_code, msg)
        return r.json() if r.content else {}

    async def _list(self, path: str, params: dict | None = None) -> list[dict]:
        return (await self._req("GET", path, params=params or {})).get("items", []) or []

    # ─── discovery ─────────────────────────────────────────────────────────
    async def version(self) -> str:
        v = await self._req("GET", "/version")
        return v.get("gitVersion", "?")

    async def kasten_version(self) -> str | None:
        """Best effort: read the k10 version from the catalog/gateway deployment label."""
        try:
            d = await self._req("GET", f"/apis/apps/v1/namespaces/{self.ns}/deployments/catalog-svc")
            labels = d.get("metadata", {}).get("labels", {})
            return labels.get("helm.sh/chart", "").replace("k10-", "") or labels.get("version")
        except KastenError:
            return None

    async def can_i(self, verb: str, group: str, resource: str, namespace: str | None = None) -> bool:
        body = {"apiVersion": "authorization.k8s.io/v1", "kind": "SelfSubjectAccessReview",
                "spec": {"resourceAttributes": {"verb": verb, "group": group, "resource": resource,
                                                "namespace": namespace or ""}}}
        r = await self._req("POST", "/apis/authorization.k8s.io/v1/selfsubjectaccessreviews", json=body)
        return bool((r.get("status") or {}).get("allowed"))

    # ─── config CRs ────────────────────────────────────────────────────────
    async def list_presets(self) -> list[dict]:
        return await self._list(f"{CFG}/namespaces/{self.ns}/policypresets")

    async def list_policies(self) -> list[dict]:
        return await self._list(f"{CFG}/namespaces/{self.ns}/policies")

    async def list_profiles(self) -> list[dict]:
        return await self._list(f"{CFG}/namespaces/{self.ns}/profiles")

    async def get_preset(self, name: str) -> dict:
        return await self._req("GET", f"{CFG}/namespaces/{self.ns}/policypresets/{name}")

    async def create_preset(self, name: str, spec: dict, labels: dict | None = None) -> dict:
        body = {
            "apiVersion": "config.kio.kasten.io/v1alpha1",
            "kind": "PolicyPreset",
            "metadata": {"name": name, "namespace": self.ns, "labels": labels or {}},
            "spec": spec,
        }
        return await self._req("POST", f"{CFG}/namespaces/{self.ns}/policypresets", json=body)

    async def replace_preset_spec(self, name: str, spec: dict, labels: dict | None = None) -> dict:
        cur = await self.get_preset(name)
        cur["spec"] = spec
        if labels:
            cur.setdefault("metadata", {}).setdefault("labels", {}).update(labels)
        cur.pop("status", None)
        return await self._req("PUT", f"{CFG}/namespaces/{self.ns}/policypresets/{name}", json=cur)

    async def patch_preset(self, name: str, patch: dict) -> dict:
        return await self._req(
            "PATCH", f"{CFG}/namespaces/{self.ns}/policypresets/{name}", json=patch,
            headers={"Content-Type": "application/merge-patch+json"})

    async def delete_preset(self, name: str) -> dict:
        return await self._req("DELETE", f"{CFG}/namespaces/{self.ns}/policypresets/{name}")

    # ─── actions ───────────────────────────────────────────────────────────
    async def list_runactions(self) -> list[dict]:
        # Only runs spawned by (or for) a policy carry the policyName label.
        return await self._list(f"{ACT}/namespaces/{self.ns}/runactions",
                                {"labelSelector": "k10.kasten.io/policyName"})

    async def list_subactions(self, run_name: str) -> list[dict]:
        """BackupActions (cluster-wide) + ExportActions (kasten ns) for one run."""
        sel = {"labelSelector": f"k10.kasten.io/runActionName={run_name}"}
        out: list[dict] = []
        for path in (f"{ACT}/backupactions", f"{ACT}/namespaces/{self.ns}/exportactions"):
            try:
                out.extend(await self._list(path, sel))
            except KastenError:
                pass
        return out
