"""ArgoCD manifest / Helm index builders used by the end-to-end tests."""

GITOPS_REF_SOURCE = """\
    - repoURL: https://github.com/smukherj1/k8s-home.git
      targetRevision: main
      ref: values
"""


def http_app(name, chart, repo_url, revision, *, multi_source=True):
    """An ArgoCD Application backed by a classic HTTP(S) Helm repository."""
    if multi_source:
        spec = f"""\
  project: default
  sources:
    - chart: {chart}
      repoURL: {repo_url}
      targetRevision: {revision}
      helm:
        releaseName: {name}
        valueFiles:
          - $values/applications/{name}/helm/values.yml
{GITOPS_REF_SOURCE}"""
    else:
        spec = f"""\
  project: default
  source:
    chart: {chart}
    repoURL: {repo_url}
    targetRevision: {revision}
    helm:
      releaseName: {name}
"""
    return f"""\
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: {name}
  namespace: argocd
spec:
{spec}  destination:
    server: https://kubernetes.default.svc
    namespace: {name}
  syncPolicy:
    automated:
      prune: true
      selfHeal: true
"""


def oci_app(name, chart, repo_url, revision):
    """An ArgoCD Application backed by an OCI registry chart."""
    return f"""\
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: {name}
  namespace: argocd
spec:
  project: default
  sources:
    - chart: {chart}
      repoURL: {repo_url}
      targetRevision: {revision}
      helm:
        releaseName: {name}
{GITOPS_REF_SOURCE}  destination:
    server: https://kubernetes.default.svc
    namespace: {name}
"""


def index_yaml(chart, versions):
    """A Helm ``index.yaml`` body, in the given (deliberately unsorted) order."""
    entries = "".join(
        f"  - apiVersion: v2\n    name: {chart}\n    version: {version}\n" for version in versions
    )
    return f"apiVersion: v1\nentries:\n  {chart}:\n{entries}"
