#!/usr/bin/env bash
# Tests the admission policies in kubernetes/platform/admission against a real
# kube-apiserver and etcd (the EKS minor version), started in Docker on a
# private network. Nothing reaches a real cluster.
# Needs docker, kubectl, openssl and jq.
#
# Usage:
#   tests/admission/run.sh                    run the policy tests
#   GITOPS_DIR=../golden-path-gitops tests/admission/run.sh
#                                             also check that squad RBAC cannot
#                                             change namespaces or policies
#   tests/admission/run.sh --audit FILE       replay a snapshot taken with
#     kubectl get namespaces,ingresses,services -A -o json > FILE
#   and list every object the policies would deny (before enforcing them).
set -euo pipefail
# Test cases pipe manifests into deny/allow; run those in this shell so the
# pass/fail counts are kept (needs Bash 4.2 or later).
shopt -s lastpipe
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "${HERE}/../.." && pwd)"
POLICIES="${REPO}/kubernetes/platform/admission"
# Official Kubernetes images, pinned by digest. Keep the minor version in step
# with kubernetes_version in terraform/platform/variables.tf.
APISERVER_IMAGE="registry.k8s.io/kube-apiserver:v1.36.8@sha256:53c232344d9313d867f6d85dbc3d777e81afe16d03143e6e300a394b545ef0cf"
ETCD_IMAGE="registry.k8s.io/etcd:3.6.9-0@sha256:38e46ab26aa2a82251d3f24cbbdaefe2e68a66346404ee4b7afe7e90db26805d"
DOMAIN="project-hub.click"
AUDIT=""
if [[ "${1:-}" == --audit ]]; then
  AUDIT="${2:?usage: run.sh --audit SNAPSHOT.json}"
  jq -e '.items | type == "array"' "$AUDIT" >/dev/null || { echo "error: not a kubectl list: $AUDIT" >&2; exit 1; }
fi
for tool in docker kubectl openssl jq; do
  command -v "$tool" >/dev/null || { echo "error: $tool is required" >&2; exit 1; }
done

# On Git Bash for Windows, stop MSYS rewriting the container's /paths.
docker() { MSYS_NO_PATHCONV=1 command docker "$@"; }
kubectl() { MSYS_NO_PATHCONV=1 command kubectl "$@"; }
# Windows builds of jq end lines with CRLF.
jq() { command jq "$@" | tr -d '\r'; }
host_path() { if command -v cygpath >/dev/null; then cygpath -w "$1"; else echo "$1"; fi; }

WORK="$(mktemp -d)"
ID="admission-test-$$"
cleanup() {
  docker rm -f "${ID}-apiserver" "${ID}-etcd" >/dev/null 2>&1 || true
  docker network rm "$ID" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

# --- start a throwaway API server ---------------------------------------------
# Test-only credentials: a fresh service account key and a random admin token.
mkdir "${WORK}/cfg"
openssl genrsa -out "${WORK}/cfg/sa.key" 2048 2>/dev/null
openssl rsa -in "${WORK}/cfg/sa.key" -pubout -out "${WORK}/cfg/sa.pub" 2>/dev/null
TOKEN="$(openssl rand -hex 24)"
echo "${TOKEN},admin,1,\"system:masters\"" >"${WORK}/cfg/tokens.csv"
chmod 755 "${WORK}/cfg"
chmod 644 "${WORK}"/cfg/*

docker network create "$ID" >/dev/null
docker run -d --name "${ID}-etcd" --network "$ID" --network-alias etcd "$ETCD_IMAGE" \
  etcd --data-dir=/tmp/etcd --listen-client-urls=http://0.0.0.0:2379 \
  --advertise-client-urls=http://etcd:2379 >/dev/null
docker create --name "${ID}-apiserver" --network "$ID" -p 127.0.0.1::6443 "$APISERVER_IMAGE" \
  kube-apiserver --etcd-servers=http://etcd:2379 --secure-port=6443 --cert-dir=/tmp/certs \
  --service-account-issuer=https://kubernetes.default.svc --service-account-key-file=/cfg/sa.pub \
  --service-account-signing-key-file=/cfg/sa.key --token-auth-file=/cfg/tokens.csv \
  --authorization-mode=RBAC --service-cluster-ip-range=10.96.0.0/16 >/dev/null
docker cp "$(host_path "${WORK}/cfg")" "${ID}-apiserver:/cfg" >/dev/null
docker start "${ID}-apiserver" >/dev/null
PORT="$(docker port "${ID}-apiserver" 6443/tcp | head -1 | sed 's/.*://')"

KUBECONFIG="$(host_path "${WORK}/kubeconfig")"
export KUBECONFIG
kubectl config set-cluster test --server="https://127.0.0.1:${PORT}" --insecure-skip-tls-verify=true >/dev/null
kubectl config set-credentials admin --token="$TOKEN" >/dev/null
kubectl config set-context test --cluster=test --user=admin >/dev/null
kubectl config use-context test >/dev/null
for _ in $(seq 1 90); do
  kubectl get --raw /readyz >/dev/null 2>&1 && break
  sleep 1
done
kubectl get --raw /readyz >/dev/null || { docker logs "${ID}-apiserver" 2>&1 | tail -20; echo "error: API server did not start" >&2; exit 1; }
echo "API server $(kubectl version -o json | jq -r .serverVersion.gitVersion) ready"

# Namespaces like the platform's (golden-path-gitops platform/namespaces), plus
# broken ones. kube-system and traefik are exempt platform namespaces.
ns() { # NAME [LABEL=VALUE...]
  local name="$1"; shift
  kubectl create namespace "$name" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  [[ "$#" -eq 0 ]] || kubectl label namespace "$name" --overwrite "$@" >/dev/null
}
if [[ -n "${GITOPS_DIR:-}" ]]; then
  kubectl apply -f "$(host_path "${GITOPS_DIR}/platform/namespaces")" >/dev/null
fi
ns links-dev team=links environment=dev
ns links-prod team=links environment=prod
ns accounts-dev team=accounts environment=dev
ns traefik
ns no-labels
ns bad-environment team=links environment=staging
ns bad-team team=Links_X environment=dev
ns reserved-team team=dev environment=prod
ns only-team team=links

kubectl apply -f "$(host_path "$POLICIES")" >/dev/null

# --- helpers ------------------------------------------------------------------
passed=0
failed=0
result() { # OK NAME [DETAIL]
  if [[ "$1" == yes ]]; then passed=$((passed + 1)); echo "PASS  $2"
  else failed=$((failed + 1)); echo "FAIL  $2"; [[ -z "${3:-}" ]] || echo "      $3"; fi
}
check() { # NAME COMMAND...: passes when the command succeeds
  local name="$1"; shift
  if "$@"; then result yes "$name"; else result no "$name"; fi
}
# Server-side dry run: the API server runs admission but stores nothing.
try_create() { # MANIFEST(stdin) -> sets OUTPUT, returns kubectl status
  OUTPUT="$(kubectl create --dry-run=server -f - 2>&1)"
}
denied_by() { # POLICY: OUTPUT shows this policy and its binding denied it
  [[ "$OUTPUT" == *"ValidatingAdmissionPolicy '$1' with binding '$1-squads' denied request"* ]]
}
deny() { # POLICY NAME < manifest
  local policy="$1" name="$2"
  if try_create; then result no "denied: $name" "was admitted"
  elif denied_by "$policy"; then result yes "denied: $name"
  else result no "denied: $name" "failed for another reason: $OUTPUT"; fi
}
# Not admitted, either by POLICY or by the API server's own validation, which
# runs first and already rejects some malformed hosts and class conflicts.
deny_any() { # POLICY NAME < manifest
  local policy="$1" name="$2"
  if try_create; then result no "rejected: $name" "was admitted"
  elif denied_by "$policy"; then result yes "rejected: $name (by the policy)"
  elif [[ "$OUTPUT" == *" is invalid: "* ]]; then result yes "rejected: $name (by API validation)"
  else result no "rejected: $name" "failed for another reason: $OUTPUT"; fi
}
allow() { # NAME < manifest
  if try_create; then result yes "admitted: $1"
  else result no "admitted: $1" "$OUTPUT"; fi
}
ingress() { # NAMESPACE HOST [EXTRA SPEC YAML] [ANNOTATIONS YAML] - prints an Ingress
  cat <<EOF
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: web
  namespace: $1
  annotations: {${4:-}}
spec:
  ingressClassName: traefik
  rules:
    - host: $2
      http:
        paths:
          - {path: /, pathType: Prefix, backend: {service: {name: web, port: {number: 80}}}}
${3:-}
EOF
}
service() { # NAMESPACE [SPEC LINES] [ANNOTATIONS YAML]
  cat <<EOF
apiVersion: v1
kind: Service
metadata:
  name: web
  namespace: $1
  annotations: {${3:-}}
spec:
  ports: [{port: 80, targetPort: 8080}]
  selector: {app: web}
${2:-}
EOF
}

# Policies are compiled in the background; wait until the binding is enforced.
for _ in $(seq 1 60); do
  try_create < <(ingress no-labels web.links.dev.${DOMAIN}) || true
  denied_by ingress-hostnames && break
  sleep 1
done
for _ in $(seq 1 60); do
  try_create < <(service links-dev "  type: NodePort") || true
  denied_by service-exposure && break
  sleep 1
done

# --- audit a snapshot ---------------------------------------------------------
if [[ -n "$AUDIT" ]]; then
  exempt="$(kubectl get validatingadmissionpolicybinding ingress-hostnames-squads -o json |
    jq -c '[.spec.matchResources.namespaceSelector.matchExpressions[0].values[]]')"
  # Recreate the snapshot's namespaces with their labels.
  jq -r '.items[] | select(.kind == "Namespace") | .metadata.name' "$AUDIT" | while read -r name; do
    labels="$(jq -r --arg n "$name" '.items[] | select(.kind == "Namespace" and .metadata.name == $n) |
      .metadata.labels // {} | to_entries[] | select(.key != "kubernetes.io/metadata.name") | "\(.key)=\(.value)"' "$AUDIT")"
    # shellcheck disable=SC2086
    ns "$name" $labels
  done
  violations=0
  while read -r item; do
    ref="$(jq -r '"\(.kind) \(.metadata.namespace)/\(.metadata.name)"' <<<"$item")"
    if try_create <<<"$item"; then echo "ok        $ref"
    elif [[ "$OUTPUT" == *"ValidatingAdmissionPolicy"* ]]; then
      violations=$((violations + 1)); echo "DENIED    $ref"; echo "          ${OUTPUT}"
    else
      violations=$((violations + 1)); echo "ERROR     $ref: ${OUTPUT}"
    fi
  done < <(jq -c --argjson exempt "$exempt" '.items[] |
    select((.kind == "Ingress" or .kind == "Service") and (.metadata.namespace as $n | $exempt | index($n) | not)) |
    select(.kind != "Service" or .metadata.namespace != "default" or .metadata.name != "kubernetes") |
    del(.status, .metadata.uid, .metadata.resourceVersion, .metadata.creationTimestamp, .metadata.generation,
        .metadata.managedFields, .metadata.ownerReferences, .spec.clusterIP, .spec.clusterIPs) |
    if .kind == "Service" then .spec.ports |= map(del(.nodePort)) | del(.spec.healthCheckNodePort) else . end' "$AUDIT")
  echo
  echo "${violations} object(s) would be denied or could not be checked"
  [[ "$violations" -eq 0 ]]
  exit
fi

# --- ingress-hostnames --------------------------------------------------------
echo "== ingress-hostnames"
DEV=".links.dev.${DOMAIN}"
PROD=".links.${DOMAIN}"
ingress links-dev "web${DEV}" | allow "own dev host"
ingress links-prod "web${PROD}" | allow "own prod host"
ingress links-dev "web${DEV}" "  tls: [{hosts: [web${DEV}], secretName: web-tls}]" | allow "own dev host with TLS"
ingress links-dev "a${DEV}" | allow "one-character service label"
# cert-manager's HTTP-01 solver Ingress, as cert-manager creates it for a
# ClusterIssuer whose solver uses ingressClassName traefik (the #101 issuer).
cat <<EOF | allow "cert-manager HTTP-01 solver Ingress for an owned host"
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  generateName: cm-acme-http-solver-
  namespace: links-dev
  labels: {acme.cert-manager.io/http01-solver: "true"}
  annotations: {nginx.ingress.kubernetes.io/whitelist-source-range: "0.0.0.0/0,::/0"}
spec:
  ingressClassName: traefik
  rules:
    - host: web${DEV}
      http:
        paths:
          - path: /.well-known/acme-challenge/abcdefghijklmnop
            pathType: ImplementationSpecific
            backend: {service: {name: cm-acme-http-solver-x7k2p, port: {number: 8089}}}
EOF

ingress links-dev "web.outside-project.invalid" | deny ingress-hostnames "host outside the project domain"
ingress links-dev "web.accounts.dev.${DOMAIN}" | deny ingress-hostnames "another squad's host"
ingress links-dev "web${PROD}" | deny ingress-hostnames "dev namespace with its prod host"
ingress links-prod "web${DEV}" | deny ingress-hostnames "prod namespace with its dev host"
ingress links-dev "links.dev.${DOMAIN}" | deny ingress-hostnames "squad-level host"
ingress links-dev "dev.${DOMAIN}" | deny ingress-hostnames "environment-level host"
ingress links-dev "${DOMAIN}" | deny ingress-hostnames "apex domain"
ingress links-dev "a.b${DEV}" | deny ingress-hostnames "two labels before the squad suffix"
ingress links-dev "'*${DEV}'" | deny ingress-hostnames "wildcard host"
ingress links-dev "Web${DEV}" | deny_any ingress-hostnames "uppercase host"
ingress links-dev "-web${DEV}" | deny_any ingress-hostnames "label starting with a hyphen"
ingress links-dev "$(printf 'a%.0s' $(seq 64))${DEV}" | deny ingress-hostnames "64-character label"
ingress links-dev "web${DEV}" "  tls: [{hosts: [web.accounts.dev.${DOMAIN}], secretName: x}]" |
  deny ingress-hostnames "foreign host only in spec.tls"
ingress links-dev "web${DEV}" "    - host: web.accounts.dev.${DOMAIN}
      http: {paths: [{path: /, pathType: Prefix, backend: {service: {name: web, port: {number: 80}}}}]}" |
  deny ingress-hostnames "second rule with a foreign host"
ingress links-dev "web${DEV}" "    - http: {paths: [{path: /, pathType: Prefix, backend: {service: {name: web, port: {number: 80}}}}]}" |
  deny ingress-hostnames "rule without a host"
ingress links-dev "web${DEV}" "  defaultBackend: {service: {name: web, port: {number: 80}}}" |
  deny ingress-hostnames "defaultBackend (catch-all)"
ingress links-dev "web${DEV}" "" "external-dns.alpha.kubernetes.io/hostname: web.accounts.dev.${DOMAIN}" |
  deny ingress-hostnames "external-dns hostname annotation"
ingress links-dev "web${DEV}" "" "external-dns.alpha.kubernetes.io/target: 192.0.2.1" |
  deny ingress-hostnames "external-dns target annotation"
# Class: only spec.ingressClassName traefik; the legacy annotation is never allowed.
ingress links-dev "web${DEV}" | sed 's/ingressClassName: traefik/ingressClassName: alb/' |
  deny ingress-hostnames "another ingress class"
ingress links-dev "web${DEV}" | sed '/ingressClassName/d' | deny ingress-hostnames "no ingress class"
ingress links-dev "web${DEV}" "" "kubernetes.io/ingress.class: alb" |
  deny_any ingress-hostnames "className traefik with legacy annotation alb"
ingress links-dev "web${DEV}" "" "kubernetes.io/ingress.class: traefik" |
  deny ingress-hostnames "className traefik with legacy annotation traefik"
ingress links-dev "web.accounts.dev.${DOMAIN}" "" "kubernetes.io/ingress.class: traefik" | sed '/ingressClassName/d' |
  deny ingress-hostnames "legacy annotation only, foreign host"
# Namespace labels are the trust anchor: missing or invalid labels deny.
ingress default "web${DEV}" | deny ingress-hostnames "default namespace (no labels)"
ingress no-labels "web${DEV}" | deny ingress-hostnames "namespace without labels"
ingress only-team "web${PROD}" | deny ingress-hostnames "namespace without an environment label (prod-form host)"
ingress only-team "web${DEV}" | deny ingress-hostnames "namespace without an environment label (dev-form host)"
ingress bad-environment "web${PROD}" | deny ingress-hostnames "environment label not dev or prod (prod-form host)"
ingress bad-environment "web.links.staging.${DOMAIN}" | deny ingress-hostnames "environment label not dev or prod (own-form host)"
ingress bad-team "web${DEV}" | deny ingress-hostnames "team label not a DNS label"
ingress reserved-team "links.dev.${DOMAIN}" | deny ingress-hostnames "team label dev (reserved)"
ingress traefik "anything.example.invalid" | allow "exempt platform namespace (traefik) is not checked"

# An UPDATE cannot swap in a foreign host; other updates still work.
ingress links-dev "web${DEV}" | kubectl create -f - >/dev/null
if OUTPUT="$(kubectl -n links-dev patch ingress web --type=json \
    -p "[{\"op\":\"replace\",\"path\":\"/spec/rules/0/host\",\"value\":\"web.accounts.dev.${DOMAIN}\"}]" 2>&1)"; then
  result no "denied: UPDATE swapping in a foreign host" "was admitted"
else
  if denied_by ingress-hostnames; then result yes "denied: UPDATE swapping in a foreign host"
  else result no "denied: UPDATE swapping in a foreign host" "$OUTPUT"; fi
fi
if OUTPUT="$(kubectl -n links-dev label ingress web release=2 2>&1)"; then result yes "admitted: UPDATE without host change"
else result no "admitted: UPDATE without host change" "$OUTPUT"; fi
kubectl -n links-dev delete ingress web >/dev/null

# --- the ExternalDNS gate against this policy --------------------------------
# scripts/enable-external-dns.sh refuses to install ExternalDNS unless, in every
# squad namespace, these server-side dry runs are denied by the policy and
# binding named in kubernetes/platform/external-dns/config.env (with exactly the
# message below) and the namespace's own host is admitted. Same Ingresses and
# command as the gate, against the real policy.
echo "== ExternalDNS gate cases (names from external-dns/config.env)"
EDNS_CONFIG="${REPO}/kubernetes/platform/external-dns/config.env"
gate_policy="$(sed -n 's/^HOSTNAME_POLICY=//p' "$EDNS_CONFIG" | tr -d '\r')"
gate_binding="$(sed -n 's/^HOSTNAME_POLICY_BINDING=//p' "$EDNS_CONFIG" | tr -d '\r')"
check "config.env names policy ${gate_policy:-<empty>} and binding ${gate_binding:-<empty>}" \
  test -n "$gate_policy" -a -n "$gate_binding"
GATE_DENIED_BY="ValidatingAdmissionPolicy '${gate_policy}' with binding '${gate_binding}' denied request"
gate_ingress() { # NAMESPACE HOST (as the gate builds it)
  jq -n --arg ns "$1" --arg host "$2" '{
    apiVersion: "networking.k8s.io/v1", kind: "Ingress",
    metadata: {name: "external-dns-gate-check", namespace: $ns},
    spec: {ingressClassName: "traefik", rules: [{host: $host, http: {paths: [{
      path: "/", pathType: "Prefix",
      backend: {service: {name: "gate-check", port: {number: 80}}}}]}}]}}'
}
gate_denied() { # NAMESPACE WHAT JSON
  local out
  if out="$(kubectl apply --dry-run=server -o name -f - <<<"$3" 2>&1)"; then result no "gate ${1}: denied: $2" "was admitted"
  elif [[ "$out" == *"$GATE_DENIED_BY"* ]]; then result yes "gate ${1}: denied: $2"
  else result no "gate ${1}: denied: $2" "not the message the gate requires: $out"; fi
}
gate_admitted() { # NAMESPACE WHAT JSON
  local out
  if out="$(kubectl apply --dry-run=server -o name -f - <<<"$3" 2>&1)"; then result yes "gate ${1}: admitted: $2"
  else result no "gate ${1}: admitted: $2" "$out"; fi
}
for gate_ns in links-dev links-prod; do
  case "$gate_ns" in
    links-dev) sfx="dev.${DOMAIN}"; other_env_sfx="${DOMAIN}" ;;
    links-prod) sfx="${DOMAIN}"; other_env_sfx="dev.${DOMAIN}" ;;
  esac
  own="gate-check.links.${sfx}"
  other_squad="gate-check.accounts.${sfx}"
  gate_denied "$gate_ns" "a host outside the project domain" "$(gate_ingress "$gate_ns" gate-check.outside-project.invalid)"
  gate_denied "$gate_ns" "another squad's host" "$(gate_ingress "$gate_ns" "$other_squad")"
  gate_denied "$gate_ns" "its own squad's host in the other environment" "$(gate_ingress "$gate_ns" "gate-check.links.${other_env_sfx}")"
  gate_denied "$gate_ns" "a lookalike squad host" "$(gate_ingress "$gate_ns" "gate-check.xlinks.${sfx}")"
  gate_denied "$gate_ns" "a wildcard host above the squad" "$(gate_ingress "$gate_ns" "*.${sfx}")"
  gate_denied "$gate_ns" "a wildcard host inside the squad" "$(gate_ingress "$gate_ns" "*.links.${sfx}")"
  gate_denied "$gate_ns" "an external-dns hostname annotation" "$(gate_ingress "$gate_ns" "$own" |
    jq --arg h "$other_squad" '.metadata.annotations["external-dns.alpha.kubernetes.io/hostname"] = $h')"
  gate_denied "$gate_ns" "an external-dns target annotation" "$(gate_ingress "$gate_ns" "$own" |
    jq '.metadata.annotations["external-dns.alpha.kubernetes.io/target"] = "192.0.2.10"')"
  gate_denied "$gate_ns" "a TLS host it does not own" "$(gate_ingress "$gate_ns" "$own" |
    jq --arg h "$other_squad" '.spec.tls = [{hosts: [$h], secretName: "gate-check-tls"}]')"
  gate_denied "$gate_ns" "another squad's host by the legacy class annotation" "$(gate_ingress "$gate_ns" "$other_squad" |
    jq 'del(.spec.ingressClassName) | .metadata.annotations["kubernetes.io/ingress.class"] = "traefik"')"
  gate_admitted "$gate_ns" "its own host" "$(gate_ingress "$gate_ns" "$own")"
  gate_admitted "$gate_ns" "its own host with TLS for the same name" "$(gate_ingress "$gate_ns" "$own" |
    jq --arg h "$own" '.spec.tls = [{hosts: [$h], secretName: "gate-check-tls"}]')"
done

# --- service-exposure ---------------------------------------------------------
echo "== service-exposure"
service links-dev | allow "ClusterIP Service (type omitted)"
service links-dev "  type: ClusterIP" | allow "ClusterIP Service"
service links-dev "  clusterIP: None" | allow "headless Service"
service no-labels | allow "ClusterIP Service in an unlabelled namespace"
service links-dev "  type: LoadBalancer" | deny service-exposure "LoadBalancer"
service links-prod "  type: LoadBalancer" | deny service-exposure "LoadBalancer in prod"
service no-labels "  type: LoadBalancer" | deny service-exposure "LoadBalancer in an unlabelled namespace"
service default "  type: LoadBalancer" | deny service-exposure "LoadBalancer in default"
service links-dev "  type: NodePort" | deny service-exposure "NodePort"
cat <<EOF | deny service-exposure "ExternalName"
apiVersion: v1
kind: Service
metadata: {name: web, namespace: links-dev}
spec: {type: ExternalName, externalName: example.invalid}
EOF
service links-dev "  externalIPs: [192.0.2.10]" | deny service-exposure "externalIPs on a ClusterIP Service"
service links-dev "  type: LoadBalancer
  loadBalancerClass: service.k8s.aws/nlb" | deny service-exposure "loadBalancerClass"
service links-dev "  type: LoadBalancer
  loadBalancerSourceRanges: [192.0.2.0/24]" | deny service-exposure "loadBalancerSourceRanges"
service links-dev "" "service.beta.kubernetes.io/aws-load-balancer-scheme: internet-facing" |
  deny service-exposure "aws-load-balancer annotation on a ClusterIP Service"
service links-dev "" "service.kubernetes.io/topology-mode: Auto" | deny service-exposure "service.kubernetes.io annotation"
service traefik "  type: LoadBalancer" | allow "exempt platform namespace (traefik): the shared NLB Service"
service links-dev | kubectl create -f - >/dev/null
if OUTPUT="$(kubectl -n links-dev patch service web -p '{"spec":{"type":"LoadBalancer"}}' 2>&1)"; then
  result no "denied: UPDATE from ClusterIP to LoadBalancer" "was admitted"
else
  if denied_by service-exposure; then result yes "denied: UPDATE from ClusterIP to LoadBalancer"
  else result no "denied: UPDATE from ClusterIP to LoadBalancer" "$OUTPUT"; fi
fi
kubectl -n links-dev delete service web >/dev/null
if OUTPUT="$(kubectl -n default label service kubernetes --overwrite checked=yes 2>&1)"; then
  result yes "admitted: UPDATE of the API server's own default/kubernetes Service"
else result no "admitted: UPDATE of the API server's own default/kubernetes Service" "$OUTPUT"; fi

# --- policy configuration -----------------------------------------------------
echo "== configuration"
foundation_domain="$(sed -n '/^variable "project_domain"/,/^}/s/^[[:space:]]*default[[:space:]]*=[[:space:]]*"\(.*\)"/\1/p' \
  "${REPO}/terraform/foundation/variables.tf")"
domain_matches() {
  [[ "$foundation_domain" == "$DOMAIN" ]] && grep -q "'.project-hub.click'" "${POLICIES}/ingress-hostnames.yaml"
}
check "policy domain matches terraform/foundation project_domain" domain_matches
exempt_ingress="$(kubectl get validatingadmissionpolicybinding ingress-hostnames-squads -o json | jq -c '.spec.matchResources')"
exempt_service="$(kubectl get validatingadmissionpolicybinding service-exposure-squads -o json | jq -c '.spec.matchResources')"
check "both bindings exempt the same platform namespaces" test "$exempt_ingress" == "$exempt_service"
all_fail_closed() {
  kubectl get validatingadmissionpolicies -o json | jq -e '[.items[] | .spec.failurePolicy == "Fail"] | all' >/dev/null
}
all_deny() {
  kubectl get validatingadmissionpolicybindings -o json | jq -e '[.items[] | .spec.validationActions == ["Deny"]] | all' >/dev/null
}
check "every policy fails closed (failurePolicy Fail)" all_fail_closed
check "every binding denies (validationActions [Deny])" all_deny
# Squads and Argo CD's dev and prod projects must not be able to reach the
# exempt namespaces or change namespaces and admission policies.
exempt_list="$(jq -r '.namespaceSelector.matchExpressions[0].values[]' <<<"$exempt_ingress")"
projects_ok=yes
for project in dev prod; do
  file="${REPO}/kubernetes/argocd/projects/${project}.yaml"
  grep -q 'clusterResourceWhitelist: \[\]' "$file" || projects_ok=no
  for n in $exempt_list; do grep -Eq "namespace: ${n}[ }]" "$file" && projects_ok=no; done
  grep -Eq 'admissionregistration|kind: Namespace' "$file" && projects_ok=no
done
result "$projects_ok" "dev and prod Argo CD projects: no cluster resources, no exempt namespace destinations"

if [[ -n "${GITOPS_DIR:-}" ]]; then
  echo "== squad RBAC (golden-path-gitops platform/namespaces)"
  can() { kubectl auth can-i "$@" --as=dev-user --as-group=links-developers --as-group=system:authenticated >/dev/null 2>&1; }
  check "squad developer can create Services in links-dev (role applied)" can create services -n links-dev
  for check in "patch namespaces" "update namespaces" "create namespaces" "delete namespaces" \
      "create validatingadmissionpolicies" "patch validatingadmissionpolicies" "delete validatingadmissionpolicies" \
      "create validatingadmissionpolicybindings" "patch validatingadmissionpolicybindings" \
      "delete validatingadmissionpolicybindings" "create ingresses -n traefik" "create services -n traefik" \
      "create ingresses -n links-prod" "create ingresses -n accounts-dev" "patch rolebindings -n links-dev" \
      "create clusterrolebindings" "escalate clusterroles"; do
    # shellcheck disable=SC2086
    if can $check >/dev/null; then result no "squad developer cannot: ${check}"
    else result yes "squad developer cannot: ${check}"; fi
  done
fi

echo
echo "${passed} passed, ${failed} failed"
[[ "$failed" -eq 0 ]]
