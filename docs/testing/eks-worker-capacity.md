# EKS Worker Capacity Assessment

**Ticket:** [TEAMBRAVO-29](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-29/)

## Objective

Evaluate whether three t3.medium workers provide sufficient capacity for the proposed Golden Path platform.

Assess CPU, memory and pod capacity, conduct a small representative test and recommend a worker configuration based on measured evidence and cost trade-offs.

## Initial worker configuration

| Configuration | Value |
|---|---|
| Instance type | t3.medium |
| Worker count | 3 |
| Availability zones | eu-west-2a, eu-west-2b, eu-west-2c |
| Total vCPU | 6 |
| Total memory | 12 GiB |
| Sustained CPU baseline | 1200m |
| Theoretical pod capacity | 51 |
| Root volume per worker | 20 GiB gp3 |

Three t3.medium workers are the initial test candidate, not a confirmed final configuration.

## Projected resource requirements

| Workload | Pods | CPU requests | Memory requests |
|---|---:|---:|---:|
| Kubernetes system components | 11 | Unverified | Unverified |
| Development applications | 8 | 400m | 512Mi |
| Production applications | 16 | 1600m | 2048Mi |
| Argo CD | 5 | 250m | 640Mi |
| Ingress, certificates and DNS | 5 | 250m | 512Mi |
| Observability | 8 | 725m | 1728Mi |
| Total | 53 | 3225m | 5440Mi |

CPU and memory totals exclude Kubernetes system component requests and node-level reservations.

Application resource requests are based on the proposed shared Helm chart and production example.

Argo CD resource requests are based on the proposed Helm values.

Ingress, certificate management, DNS and observability resource requests are provisional engineering estimates.

The application model assumes one development replica and two production replicas for each of the eight services.

## Preliminary findings

Three t3.medium workers provide a theoretical maximum of 51 pods using conventional VPC CNI secondary IP allocation.

The projected platform requires 53 pods, indicating a potential shortfall of two pod slots before rolling updates, temporary Jobs or additional workloads.

Actual allocatable resources and scheduling behaviour must be verified during live testing.

## Test procedure

### 1. Verify the cluster

Confirm that the correct EKS cluster is selected and that three t3.medium workers are Ready.

```bash
kubectl config current-context

kubectl get nodes \
    -L node.kubernetes.io/instance-type,topology.kubernetes.io/zone
```

### 2. Capture baseline capacity

```bash
kubectl get nodes -o custom-columns='NODE:.metadata.name,CPU:.status.allocatable.cpu,MEMORY:.status.allocatable.memory,PODS:.status.allocatable.pods'

kubectl describe nodes

kubectl get pods -A -o wide
```

Record allocatable CPU, memory and pod slots, together with existing workload requests.

Inspect the active VPC CNI configuration:

```bash
kubectl -n kube-system get daemonset aws-node -o yaml
```

Check whether resource utilisation metrics are available:

```bash
kubectl top nodes

kubectl top pods -A --containers
```

If these commands are unavailable, establish an appropriate metrics source before conducting the runtime test.

Account for any additional monitoring pods in the capacity assessment.

### 3. Run the scheduling test

Create the temporary namespace:

```bash
kubectl apply -f scripts/capacity-test/namespace.yaml
```

Inspect existing platform workloads before applying the synthetic manifest.

Only introduce synthetic workloads for components that are not already represented by running workloads.

If the cluster contains only the Kubernetes system components, apply the full scheduling manifest after verifying that no equivalent workloads are present:

```bash
kubectl apply -f scripts/capacity-test/scheduling.yaml
```

Inspect scheduling results:

```bash
kubectl get pods -n capacity-test -o wide

kubectl get deployments,daemonsets -n capacity-test

kubectl get events -n capacity-test \
    --field-selector reason=FailedScheduling

kubectl describe nodes
```

Record pending or failing pods and their reported causes.

Remove the synthetic scheduling workloads before the runtime test:

```bash
kubectl delete -f scripts/capacity-test/scheduling.yaml
```

Verify that the synthetic pods have been removed:

```bash
kubectl get pods -n capacity-test
```

### 4. Run the runtime test

Select one runtime scenario based on the measured available capacity.

| Scenario | CPU per pod | Memory allocation per pod | Duration |
|---|---:|---:|---:|
| Light | 200m | 512Mi | 5 minutes |
| Baseline | 400m | 1024Mi | 5 minutes |
| Burst | 1000m | 1536Mi | 10 minutes |

Inspect the selected manifest before applying it.

For example, to run the baseline scenario:

```bash
scripts/capacity-test/render-runtime.sh baseline
```

Apply the selected scenario:

```bash
scripts/capacity-test/render-runtime.sh baseline |
    kubectl apply -f -
```

Verify pod placement:

```bash
kubectl get pods -n capacity-test -o wide
```

Collect measurements while all three test pods are running:

```bash
kubectl top nodes

kubectl top pods -n capacity-test --containers

kubectl describe nodes
```

Check workload completion:

```bash
kubectl get jobs,pods -n capacity-test

kubectl logs -n capacity-test \
    -l app=capacity-runtime-baseline \
    --prefix=true

kubectl get events -n capacity-test
```

Review CloudWatch CPU utilisation and CPU credit metrics for the corresponding test period.

The runtime test measures controlled resource consumption, not production application performance.

### 5. Cleanup

Capture all required evidence before removing the test namespace.

```bash
kubectl delete namespace capacity-test

kubectl get pods -A

kubectl get nodes
```

Coordinate infrastructure teardown with the team.

## Test results

Pending live testing.

## Spare capacity

Pending live testing.

## Cost trade-offs

Pending final comparison.

## Recommendation

Pending live testing.

## Limitations

Synthetic workloads reproduce projected pod counts and resource requests but do not reproduce real application behaviour.

The runtime test measures controlled CPU and memory consumption independently of the complete projected platform.

The assessment does not establish production throughput, latency or long-term workload performance.
