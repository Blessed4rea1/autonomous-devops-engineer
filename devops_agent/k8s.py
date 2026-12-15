"""Kubernetes deployment generation: hardened raw manifests and a parameterised Helm chart.

Defaults follow the Kubernetes Pod Security "restricted" profile:
non-root, read-only root filesystem, all capabilities dropped, no privilege
escalation, RuntimeDefault seccomp, explicit resource requests and limits,
liveness/readiness probes, an autoscaler, a disruption budget and a
default-deny NetworkPolicy that only admits traffic to the service port.
"""
from __future__ import annotations

import re

import yaml

from .detect import ProjectProfile

DEFAULT_PORT = 8000


def dns_name(name: str) -> str:
    """RFC 1123 label: lowercase alphanumerics and '-', max 63 chars."""
    n = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    return (n or "app")[:63].rstrip("-")


def _security_context() -> dict:
    return {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
            "runAsNonRoot": True, "runAsUser": 10001, "capabilities": {"drop": ["ALL"]}}


def manifests(p: ProjectProfile, name: str, image: str, replicas: int = 2,
              health_path: str = "/healthz", namespace: str | None = None) -> list[dict]:
    """``image`` should carry an immutable tag (e.g. the git SHA); CI substitutes the digest."""
    name = dns_name(name)
    namespace = dns_name(namespace or name)
    port = p.port or DEFAULT_PORT
    labels = {"app.kubernetes.io/name": name, "app.kubernetes.io/managed-by": "devops-agent"}
    probe = {"httpGet": {"path": health_path, "port": "http"}, "periodSeconds": 10, "timeoutSeconds": 2}
    deployment = {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": name, "namespace": namespace, "labels": labels,
                     "annotations": {"checkov.io/skip1": "CKV_K8S_43=image digest is pinned by the CD pipeline"}},
        "spec": {
            "replicas": replicas,
            "revisionHistoryLimit": 5,
            "strategy": {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0}},
            "selector": {"matchLabels": {"app.kubernetes.io/name": name}},
            "template": {
                "metadata": {"labels": labels,
                             "annotations": {"prometheus.io/scrape": "true",
                                             "prometheus.io/port": str(port),
                                             "prometheus.io/path": "/metrics"}},
                "spec": {
                    "automountServiceAccountToken": False,
                    "securityContext": {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}},
                    "containers": [{
                        "name": name, "image": image, "imagePullPolicy": "Always",
                        "ports": [{"name": "http", "containerPort": port}],
                        "env": [{"name": "PORT", "value": str(port)}],
                        "readinessProbe": {**probe, "initialDelaySeconds": 2},
                        "livenessProbe": {**probe, "initialDelaySeconds": 10, "failureThreshold": 3},
                        "resources": {"requests": {"cpu": "50m", "memory": "64Mi"},
                                      "limits": {"cpu": "500m", "memory": "256Mi"}},
                        "securityContext": _security_context(),
                        "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}],
                    }],
                    "volumes": [{"name": "tmp", "emptyDir": {}}],
                },
            },
        },
    }
    service = {"apiVersion": "v1", "kind": "Service",
               "metadata": {"name": name, "namespace": namespace, "labels": labels},
               "spec": {"type": "ClusterIP", "selector": {"app.kubernetes.io/name": name},
                        "ports": [{"name": "http", "port": 80, "targetPort": "http"}]}}
    hpa = {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
           "metadata": {"name": name, "namespace": namespace, "labels": labels},
           "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": name},
                    "minReplicas": replicas, "maxReplicas": max(replicas * 5, 3),
                    "metrics": [{"type": "Resource", "resource": {
                        "name": "cpu", "target": {"type": "Utilization", "averageUtilization": 70}}}]}}
    pdb = {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget",
           "metadata": {"name": name, "namespace": namespace, "labels": labels},
           "spec": {"minAvailable": 1, "selector": {"matchLabels": {"app.kubernetes.io/name": name}}}}
    netpol = {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
              "metadata": {"name": name, "namespace": namespace, "labels": labels},
              "spec": {"podSelector": {"matchLabels": {"app.kubernetes.io/name": name}},
                       "policyTypes": ["Ingress"],
                       "ingress": [{"ports": [{"protocol": "TCP", "port": port}]}]}}
    return [deployment, service, hpa, pdb, netpol]


def manifests_yaml(*args, **kwargs) -> str:
    docs = manifests(*args, **kwargs)
    ns = {"apiVersion": "v1", "kind": "Namespace", "metadata": {
        "name": docs[0]["metadata"]["namespace"],
        "labels": {"pod-security.kubernetes.io/enforce": "restricted",
                   "pod-security.kubernetes.io/enforce-version": "latest"}}}
    return yaml.safe_dump_all([ns, *docs], sort_keys=False)


# ----------------------------------------------------------------------- Helm
_HELPERS = """{{- define "app.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "app.labels" -}}
app.kubernetes.io/name: {{ include "app.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end -}}

{{- define "app.selector" -}}
app.kubernetes.io/name: {{ include "app.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}
"""

_DEPLOYMENT = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ include "app.name" . }}
  labels: {{- include "app.labels" . | nindent 4 }}
  annotations:
    checkov.io/skip1: CKV_K8S_21=namespace is chosen at install time with helm --namespace
    checkov.io/skip2: CKV_K8S_43=set image.digest to pin by digest; CD supplies it per release
spec:
  {{- if not .Values.autoscaling.enabled }}
  replicas: {{ .Values.replicaCount }}
  {{- end }}
  revisionHistoryLimit: 5
  strategy:
    type: RollingUpdate
    rollingUpdate: {maxSurge: 1, maxUnavailable: 0}
  selector:
    matchLabels: {{- include "app.selector" . | nindent 6 }}
  template:
    metadata:
      labels: {{- include "app.selector" . | nindent 8 }}
      annotations:
        prometheus.io/scrape: "true"
        prometheus.io/port: {{ .Values.containerPort | quote }}
        prometheus.io/path: /metrics
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        seccompProfile: {type: RuntimeDefault}
      containers:
        - name: {{ include "app.name" . }}
          {{- if .Values.image.digest }}
          image: "{{ .Values.image.repository }}@{{ .Values.image.digest }}"
          {{- else }}
          image: "{{ .Values.image.repository }}:{{ .Values.image.tag | default .Chart.AppVersion }}"
          {{- end }}
          imagePullPolicy: {{ .Values.image.pullPolicy }}
          ports:
            - {name: http, containerPort: {{ .Values.containerPort }}}
          env:
            - {name: PORT, value: {{ .Values.containerPort | quote }}}
          readinessProbe:
            httpGet: {path: {{ .Values.healthPath }}, port: http}
            initialDelaySeconds: 2
            periodSeconds: 10
          livenessProbe:
            httpGet: {path: {{ .Values.healthPath }}, port: http}
            initialDelaySeconds: 10
            periodSeconds: 10
            failureThreshold: 3
          resources: {{- toYaml .Values.resources | nindent 12 }}
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            runAsNonRoot: true
            runAsUser: 10001
            capabilities: {drop: [ALL]}
          volumeMounts:
            - {name: tmp, mountPath: /tmp}
      volumes:
        - {name: tmp, emptyDir: {}}
"""

_SERVICE = """apiVersion: v1
kind: Service
metadata:
  name: {{ include "app.name" . }}
  labels: {{- include "app.labels" . | nindent 4 }}
  annotations:
    checkov.io/skip1: CKV_K8S_21=namespace is chosen at install time with helm --namespace
spec:
  type: {{ .Values.service.type }}
  selector: {{- include "app.selector" . | nindent 4 }}
  ports:
    - {name: http, port: {{ .Values.service.port }}, targetPort: http}
"""

_HPA = """{{- if .Values.autoscaling.enabled }}
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: {{ include "app.name" . }}
  labels: {{- include "app.labels" . | nindent 4 }}
spec:
  scaleTargetRef: {apiVersion: apps/v1, kind: Deployment, name: {{ include "app.name" . }}}
  minReplicas: {{ .Values.autoscaling.minReplicas }}
  maxReplicas: {{ .Values.autoscaling.maxReplicas }}
  metrics:
    - type: Resource
      resource:
        name: cpu
        target: {type: Utilization, averageUtilization: {{ .Values.autoscaling.targetCPU }}}
{{- end }}
"""

_PDB = """{{- if .Values.podDisruptionBudget.enabled }}
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: {{ include "app.name" . }}
  labels: {{- include "app.labels" . | nindent 4 }}
spec:
  minAvailable: {{ .Values.podDisruptionBudget.minAvailable }}
  selector:
    matchLabels: {{- include "app.selector" . | nindent 6 }}
{{- end }}
"""

_NETPOL = """{{- if .Values.networkPolicy.enabled }}
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{ include "app.name" . }}
  labels: {{- include "app.labels" . | nindent 4 }}
spec:
  podSelector:
    matchLabels: {{- include "app.selector" . | nindent 6 }}
  policyTypes: [Ingress]
  ingress:
    - ports:
        - {protocol: TCP, port: {{ .Values.containerPort }}}
{{- end }}
"""

_TEST = """apiVersion: v1
kind: Pod
metadata:
  name: "{{ include "app.name" . }}-smoke-test"
  labels: {{- include "app.labels" . | nindent 4 }}
  annotations:
    "helm.sh/hook": test
    "helm.sh/hook-delete-policy": before-hook-creation,hook-succeeded
    checkov.io/skip1: CKV_K8S_21=namespace is chosen at install time with helm --namespace
    checkov.io/skip2: CKV_K8S_43=test image is pinned by version tag
    checkov.io/skip3: CKV_K8S_8=one-shot test pod; a liveness probe does not apply
    checkov.io/skip4: CKV_K8S_9=one-shot test pod; a readiness probe does not apply
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext:
    runAsNonRoot: true
    runAsUser: 65534
    seccompProfile: {type: RuntimeDefault}
  containers:
    - name: curl
      image: curlimages/curl:8.11.0
      imagePullPolicy: Always
      args: ["-fsS", "--retry", "5", "--retry-connrefused",
             "http://{{ include "app.name" . }}:{{ .Values.service.port }}{{ .Values.healthPath }}"]
      resources:
        requests: {cpu: 10m, memory: 16Mi}
        limits: {cpu: 100m, memory: 32Mi}
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities: {drop: [ALL]}
"""


def helm_chart(p: ProjectProfile, name: str, image_repo: str, version: str = "0.1.0") -> dict[str, str]:
    """Return {relative_path: content} for a complete, lint-clean Helm chart."""
    name = dns_name(name)
    port = p.port or DEFAULT_PORT
    chart = {"apiVersion": "v2", "name": name, "description": f"Helm chart for {name} (generated by devops-agent)",
             "type": "application", "version": version, "appVersion": version}
    values = {
        "replicaCount": 2,
        "image": {"repository": image_repo, "tag": "", "digest": "", "pullPolicy": "Always"},
        "containerPort": port,
        "healthPath": "/healthz",
        "service": {"type": "ClusterIP", "port": 80},
        "resources": {"requests": {"cpu": "50m", "memory": "64Mi"},
                      "limits": {"cpu": "500m", "memory": "256Mi"}},
        "autoscaling": {"enabled": True, "minReplicas": 2, "maxReplicas": 10, "targetCPU": 70},
        "podDisruptionBudget": {"enabled": True, "minAvailable": 1},
        "networkPolicy": {"enabled": True},
    }
    base = name
    return {
        f"{base}/Chart.yaml": yaml.safe_dump(chart, sort_keys=False),
        f"{base}/values.yaml": yaml.safe_dump(values, sort_keys=False),
        f"{base}/.helmignore": ".git/\n*.swp\n*.bak\n*.tmp\n",
        f"{base}/templates/_helpers.tpl": _HELPERS,
        f"{base}/templates/deployment.yaml": _DEPLOYMENT,
        f"{base}/templates/service.yaml": _SERVICE,
        f"{base}/templates/hpa.yaml": _HPA,
        f"{base}/templates/pdb.yaml": _PDB,
        f"{base}/templates/networkpolicy.yaml": _NETPOL,
        f"{base}/templates/tests/smoke-test.yaml": _TEST,
    }
