# EKS Worker Capacity Assessment

**Ticket:** [TEAMBRAVO-29](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-29/)

**Test date:** 14 December 2026

**Region:** eu-west-2

**Cluster:** linkly-eks

## 1. Objective

Evaluate whether three t3.medium workers provide sufficient capacity for the proposed Golden Path platform.

Assess CPU, memory and pod capacity, conduct representative scheduling and runtime tests, and recommend a worker configuration based on measured evidence and cost trade-offs.

This assessment provides worker sizing evidence for TEAMBRAVO-21. It does not provision a separate EKS cluster or modify the existing infrastructure.

## 2. Executive summary

Three t3.medium workers cannot accommodate the complete projected platform under the current cluster configuration.

The projected platform requires 53 pods, but the cluster provides only 51 allocatable pod slots.

Live scheduling tests confirmed this limitation:

- 42 synthetic pods were requested alongside 11 existing system pods.
- 40 synthetic pods successfully reached Running.
- Two synthetic pods remained Pending.
- All three workers reached their maximum pod capacity.
- CPU and memory scheduling headroom remained available.

A separate ten-minute runtime test completed successfully on all three workers. The workers accommodated the controlled CPU and memory workload using accumulated CPU credits.

The recommended options are:

- Four t3.medium workers as the budget-conscious configuration.
- Three t3.large workers where greater operational headroom is required.
- AMD-based t3a equivalents as lower-cost alternatives.

Alternative configurations have not been validated through live testing.

## 3. Initial worker configuration

| Configuration | Value |
|---|---|
| Instance type | t3.medium |
| Worker count | 3 |
| Capacity type | On-Demand |
| Availability zones | eu-west-2a, eu-west-2b, eu-west-2c |
| Kubernetes version | v1.36.7 |
| Operating system | Amazon Linux 2023 |
| Architecture | x86_64 |
| Total vCPU | 6 |
| Total advertised memory | 12 GiB |
| Sustained CPU baseline | 1200m |
| Root volume per worker | 20 GiB gp3 |

Three t3.medium workers were the initial test candidate, not a confirmed final configuration.

## 4. Actual worker capacity

### 4.1 Allocatable resources

All three workers reported identical allocatable resources.

| Resource | Per worker | Cluster total |
|---|---:|---:|
| Raw CPU | 2000m | 6000m |
| Advertised memory | 4096Mi | 12288Mi |
| Allocatable CPU | 1930m | 5790m |
| Allocatable memory | 3372864Ki | 10118592Ki |
| Allocatable memory (MiB) | 3293.81Mi | 9881.44Mi |
| Allocatable pod slots | 17 | 51 |

Allocatable resources, rather than advertised EC2 specifications, are used when assessing Kubernetes scheduling capacity.

### 4.2 Existing system workloads

The cluster contained only the four managed EKS add-ons before testing.

| Component | Pods | CPU requests | Memory requests |
|---|---:|---:|---:|
| VPC CNI | 3 | 150m | 0Mi |
| CoreDNS | 2 | 200m | 140Mi |
| Pod Identity Agent | 3 | 0m | 0Mi |
| kube-proxy | 3 | 300m | 0Mi |
| **Total** | **11** | **650m** | **140Mi** |

Zero resource requests do not indicate zero resource consumption.

### 4.3 Baseline scheduling headroom

| Resource | Allocatable | Requested | Unrequested |
|---|---:|---:|---:|
| CPU | 5790m | 650m | 5140m |
| Memory | 9881.44Mi | 140Mi | 9741.44Mi |
| Pod slots | 51 | 11 | 40 |

All three workers were Ready, all system pods were Running, and no container restarts or node pressure conditions were observed.

## 5. Projected platform requirements

| Workload | Pods | CPU requests | Memory requests |
|---|---:|---:|---:|
| Kubernetes system components | 11 | 650m | 140Mi |
| Development applications | 8 | 400m | 512Mi |
| Production applications | 16 | 1600m | 2048Mi |
| Argo CD | 5 | 250m | 640Mi |
| Ingress, certificates and DNS | 5 | 250m | 512Mi |
| Observability | 8 | 725m | 1728Mi |
| **Total** | **53** | **3875m** | **5580Mi** |

### 5.1 Assumptions

- Kubernetes system resource requests were measured from the live cluster.
- Application resource requests are based on the proposed shared Helm chart and production example.
- The application model assumes one development replica and two production replicas for each of the eight services.
- Argo CD resource requests are based on the proposed Helm values.
- Ingress, certificate management, DNS and observability resource requests are provisional engineering estimates.
- Node Exporter runs as a DaemonSet with one pod per worker.
- Temporary installation Jobs, rolling-update surge pods and additional platform components are excluded.

### 5.2 Projected capacity

| Resource | Allocatable | Projected requirement | Projected headroom |
|---|---:|---:|---:|
| CPU | 5790m | 3875m | 1915m |
| Memory | 9881.44Mi | 5580Mi | 4301.44Mi |
| Pod slots | 51 | 53 | -2 |

The projected platform requires approximately 104% of the available pod capacity.

Aggregate CPU and memory requests remain below allocatable capacity, but there are insufficient pod slots to schedule the complete platform.

## 6. Live scheduling test

### 6.1 Method

Synthetic workloads were deployed using lightweight pause containers.

The manifests reproduce the projected pod counts and resource requests without executing real application or platform software.

The test was conducted against the existing EKS cluster while only the Kubernetes system components were running.

Test resources were isolated within the temporary `capacity-test` namespace.

### 6.2 Results

| Metric | Expected | Observed |
|---|---:|---:|
| Worker nodes | 3 | 3 |
| Existing system pods | 11 | 11 |
| Synthetic pods requested | 42 | 42 |
| Synthetic pods scheduled | 40 | 40 |
| Synthetic pods Pending | 2 | 2 |
| Total scheduled pods | 51 | 51 |
| Spare pod slots | 0 | 0 |

After approximately five minutes, the synthetic pod status was:

```text
2 Pending
40 Running
```

The two Pending workloads were:

- synthetic-kube-state-metrics
- synthetic-prometheus-operator

The Kubernetes scheduler reported:

```text
0/3 nodes are available: 3 Too many pods.
no new claims to deallocate,
preemption: 0/3 nodes are available:
3 No preemption victims found for incoming pod.
```

The particular workloads that remained Pending were not inherently defective. They encountered the pod capacity limit after other workloads had already been assigned to nodes.

### 6.3 Actual resource allocations

| Resource | eu-west-2a | eu-west-2b | eu-west-2c | Total |
|---|---:|---:|---:|---:|
| CPU requests | 1575m | 1050m | 1100m | 3725m |
| Memory requests | 2438Mi | 1286Mi | 1600Mi | 5324Mi |
| Scheduled pods | 17 | 17 | 17 | 51 |

### 6.4 Actual spare scheduling capacity

| Resource | eu-west-2a | eu-west-2b | eu-west-2c | Total |
|---|---:|---:|---:|---:|
| Unrequested CPU | 355m | 880m | 830m | 2065m |
| Unrequested memory | 855.81Mi | 2007.81Mi | 1693.81Mi | 4557.44Mi |
| Spare pod slots | 0 | 0 | 0 | 0 |

| Resource | Allocated | Spare |
|---|---:|---:|
| CPU requests | 64.34% | 35.66% |
| Memory requests | 53.88% | 46.12% |
| Pod slots | 100% | 0% |

The cluster reached its maximum pod capacity despite retaining approximately 2.065 vCPU and 4.45 GiB of unrequested memory.

### 6.5 Accounting for unscheduled workloads

| Pending workload | CPU request | Memory request |
|---|---:|---:|
| kube-state-metrics | 50m | 128Mi |
| Prometheus Operator | 100m | 128Mi |
| **Total** | **150m** | **256Mi** |

Adding the unscheduled requests to the observed scheduled allocations produces the same totals as the projected platform model.

| Resource | Scheduled | Pending | Total required |
|---|---:|---:|---:|
| CPU | 3725m | 150m | 3875m |
| Memory | 5324Mi | 256Mi | 5580Mi |
| Pods | 51 | 2 | 53 |

### 6.6 Additional networking observation

Multiple synthetic pods initially reported the following warning:

```text
FailedCreatePodSandBox

plugin type="aws-cni" name="aws-cni" failed (add):
add cmd: failed to assign an IP address to container
```

These warnings affected pods that had already been assigned to workers.

All 40 scheduled synthetic pods subsequently reached Running. The IP allocation failures were therefore transient.

The underlying cause was not investigated.

This observation should be considered during future platform deployment testing, particularly when creating multiple workloads concurrently.

### 6.7 Scheduling test conclusion

**Result: Fail**

Three t3.medium workers cannot schedule the complete projected platform under the current cluster configuration.

Pod density was the demonstrated scheduling constraint.

CPU and memory requests alone did not prevent the scheduled workloads from running.

The scheduling workloads were removed before the runtime test.

## 7. Live runtime test

### 7.1 Method

A controlled CPU and memory workload was deployed independently of the synthetic scheduling workloads.

The burst scenario was selected because its resource consumption approximates the magnitude of the projected platform resource requests.

Required pod anti-affinity ensured that one runtime pod was placed on each worker.

| Parameter | Per pod | Total |
|---|---:|---:|
| Runtime pods | 1 per worker | 3 |
| CPU request | 1000m | 3000m |
| CPU limit | 1000m | 3000m |
| Memory allocation | 1536Mi | 4608Mi |
| Memory request | 1600Mi | 4800Mi |
| Memory limit | 1664Mi | 4992Mi |
| Execution duration | 600 seconds | 600 seconds |

The Metrics API was unavailable.

Runtime CPU and memory measurements were obtained directly from the kubelet Summary API without installing additional monitoring components.

### 7.2 Baseline measurements

Captured at approximately 17:07 UTC, before the runtime test.

| Worker | CPU usage | Memory working set |
|---|---:|---:|
| eu-west-2a | 33.93m | 566.17Mi |
| eu-west-2b | 35.78m | 552.21Mi |
| eu-west-2c | 24.89m | 546.79Mi |
| **Total** | **94.60m** | **1665.17Mi** |

The workers were operating well below their sustained CPU baseline.

### 7.3 CPU measurements

Test start: 17:08:31 UTC.

| Worker | Baseline | 17:09 UTC | 17:12 UTC | 17:17 UTC |
|---|---:|---:|---:|---:|
| eu-west-2a | 33.93m | 1157.41m | 1040.03m | 1036.53m |
| eu-west-2b | 35.78m | 971.90m | 822.35m | 872.84m |
| eu-west-2c | 24.89m | 1155.15m | 901.52m | 973.94m |
| **Total** | **94.60m** | **3284.46m** | **2763.90m** | **2883.32m** |

| Measurement | Result |
|---|---:|
| Mean runtime CPU usage | 2977.22m |
| Mean increase above baseline | 2882.62m |
| Mean raw CPU utilisation | 49.62% |
| Highest sampled aggregate CPU usage | 3284.46m |
| Highest sampled aggregate CPU utilisation | 54.74% |

The mean is calculated from three point-in-time snapshots and is not a continuous or time-weighted average.

All workers exceeded their sustained CPU baseline of 400m during the captured runtime samples.

### 7.4 Memory measurements

| Worker | Baseline | 17:09 UTC | 17:12 UTC | 17:17 UTC |
|---|---:|---:|---:|---:|
| eu-west-2a | 566.17Mi | 2113.77Mi | 2109.92Mi | 2109.23Mi |
| eu-west-2b | 552.21Mi | 2099.11Mi | 2095.44Mi | 2095.98Mi |
| eu-west-2c | 546.79Mi | 2097.46Mi | 2093.38Mi | 2091.91Mi |
| **Total** | **1665.17Mi** | **6310.34Mi** | **6298.74Mi** | **6297.12Mi** |

| Measurement | Result |
|---|---:|
| Mean runtime working set | 6302.07Mi |
| Mean increase above baseline | 4636.90Mi |
| Intended additional allocation | 4608Mi |
| Difference | 28.90Mi |

The memory working set remained consistent across the three runtime samples.

The observed increase was close to the intended memory allocation.

### 7.5 Runtime completion

```text
NAME                               STATUS     COMPLETIONS   DURATION
job.batch/capacity-runtime-burst   Complete   3/3           10m
```

All three workload logs confirmed:

```text
Allocating 1536 MiB of memory
Starting CPU workload for 600 seconds
Runtime test completed
```

| Check | Result |
|---|---|
| Job completions | 3/3 |
| Runtime pod placement | One per worker |
| Container restarts | 0 |
| Failed runtime pods | 0 |
| Runtime warning events | None observed |
| Nodes Ready after completion | 3/3 |
| Memory pressure after completion | False |
| Disk pressure after completion | False |
| PID pressure after completion | False |

### 7.6 Runtime test conclusion

**Result: Pass**

All three t3.medium workers successfully accommodated the controlled ten-minute CPU and memory workload.

This demonstrates short-duration burst capability, not sustained production performance.

The runtime test was conducted separately from the complete projected platform because the scheduling test had already demonstrated insufficient pod capacity.

## 8. CPU credit analysis

### 8.1 Measured CPU credit balances

CloudWatch metrics were collected at five-minute intervals.

| Time (UTC) | eu-west-2a | eu-west-2b | eu-west-2c |
|---|---:|---:|---:|
| 17:00 | 35.99 | 34.95 | 35.66 |
| 17:05 | 37.61 | 36.52 | 37.26 |
| 17:10 | 37.52 | 37.09 | 37.67 |
| 17:15 | 34.32 | 34.30 | 34.57 |
| 17:20 | 32.80 | 32.46 | 32.57 |

The workers accumulated credits before the test and consumed accumulated credits during the burst workload.

All workers retained positive credit balances.

The `CPUSurplusCreditBalance` metric returned zero for all workers throughout the sampled period.

No surplus credit balance was observed. Actual surplus credit charges were not independently verified.

### 8.2 Sustained CPU implications

Each t3.medium worker provides:

- 2 vCPU maximum capacity.
- 400m sustained CPU baseline.
- 24 CPU credits earned per hour.

If a worker continuously consumes 1000m:

```text
CPU credits consumed per hour = 60
CPU credits earned per hour   = 24
Net credit consumption        = 36 credits/hour
```

With approximately 33 credits remaining:

```text
33 / 36 = 0.92 hours
```

The accumulated credit balance would support approximately 55 minutes of continuous 1000m consumption under these simplified assumptions.

This is an illustrative calculation, not a measured endurance result.

Sustained consumption above the baseline introduces a performance or additional cost risk, depending on the configured CPU credit mode.

## 9. Alternative worker configurations

The following configurations were evaluated using previously collected instance specifications and pricing.

| Configuration | Raw vCPU | Raw RAM | Estimated pod capacity | Projected pods | Spare slots |
|---|---:|---:|---:|---:|---:|
| 3 x t3.medium | 6 | 12 GiB | 51 | 53 | -2 |
| 3 x t3a.medium | 6 | 12 GiB | 51 | 53 | -2 |
| 4 x t3.medium | 8 | 16 GiB | 68 | 57 | 11 |
| 4 x t3a.medium | 8 | 16 GiB | 68 | 57 | 11 |
| 3 x t3.large | 6 | 24 GiB | 105 | 53 | 52 |
| 3 x t3a.large | 6 | 24 GiB | 105 | 53 | 52 |
| 3 x m7i-flex.large | 6 | 24 GiB | 87 | 53 | 34 |
| 3 x m7i.large | 6 | 24 GiB | 87 | 53 | 34 |

Four-worker configurations include four additional DaemonSet pods:

- VPC CNI.
- kube-proxy.
- Pod Identity Agent.
- Node Exporter.

Alternative pod capacities are theoretical estimates based on conventional VPC CNI secondary IP allocation.

Actual kubelet limits, resource availability and scheduling behaviour must be verified if an alternative configuration is adopted.

### 9.1 Horizontal versus vertical scaling

| Consideration | 4 x medium | 3 x large |
|---|---|---|
| Maximum CPU capacity | 8 vCPU | 6 vCPU |
| Sustained CPU baseline | 1600m | 1800m |
| Advertised memory | 16 GiB | 24 GiB |
| Estimated pod capacity | 68 | 105 |
| Projected workload | 57 pods | 53 pods |
| Estimated spare pod slots | 11 | 52 |
| Estimated spare pod capacity | 16.2% | 49.5% |
| DaemonSet overhead | Higher | Lower |
| Distribution across three AZs | Uneven | Even, assuming one worker per AZ |

Horizontal scaling provides greater maximum aggregate CPU capacity at a lower cost.

Vertical scaling provides greater memory, sustained CPU capacity and pod headroom while retaining three workers.

### 9.2 Single-worker failure consideration

| Configuration | Remaining estimated pod capacity | Remaining projected pod requirement |
|---|---:|---:|
| 4 x medium | 51 | 53 |
| 3 x large | 70 | 49 |

The three-large-worker configuration provides sufficient theoretical pod slots following the loss of one worker.

The four-medium-worker configuration does not.

This comparison only considers pod capacity and does not establish successful application recovery, resource availability, storage accessibility or availability zone fault tolerance.

No failure scenario was tested.

## 10. Cost trade-offs

The estimated costs use previously collected On-Demand pricing for eu-west-2.

Base infrastructure includes:

- EKS control plane.
- EC2 worker instances.
- Worker root volumes.
- Estimated regional NAT gateway charges.
- Associated NAT public IPv4 charges.

The estimates exclude additional load balancers, additional storage, variable network charges and potential CPU surplus credit charges.

| Configuration | Worker cost/hour | Base infrastructure/hour | 160-hour cost | Difference |
|---|---:|---:|---:|---:|
| 3 x t3.medium | $0.1416 | $0.4142 | $66.27 | - |
| 3 x t3a.medium | $0.1275 | $0.4001 | $64.02 | -$2.25 |
| 4 x t3.medium | $0.1888 | $0.4640 | $74.24 | +$7.97 |
| 4 x t3a.medium | $0.1700 | $0.4452 | $71.23 | +$4.96 |
| 3 x t3.large | $0.2832 | $0.5558 | $88.93 | +$22.66 |
| 3 x t3a.large | $0.2550 | $0.5276 | $84.42 | +$18.15 |
| 3 x m7i-flex.large | $0.3322 | $0.6048 | $96.77 | +$30.50 |
| 3 x m7i.large | $0.3497 | $0.6223 | $99.57 | +$33.30 |

Differences are relative to the original three t3.medium workers and are subject to rounding.

### 10.1 Runtime budget

The allocated infrastructure runtime budget is $85.

| Configuration | Estimated 160-hour cost | Remaining runtime budget |
|---|---:|---:|
| 3 x t3.medium | $66.27 | $18.73 |
| 4 x t3.medium | $74.24 | $10.76 |
| 4 x t3a.medium | $71.23 | $13.77 |
| 3 x t3.large | $88.93 | -$3.93 |
| 3 x t3a.large | $84.42 | $0.58 |

Three t3.large workers would exceed the allocated runtime budget before additional platform costs.

Three t3a.large workers would leave insufficient budget for additional platform costs over the full planned runtime.

The actual affordable runtime depends on the complete deployed infrastructure and remaining expenditure.

## 11. Recommendation

### 11.1 Primary option: four t3.medium workers

Recommend four t3.medium workers as the initial budget-conscious simulation configuration.

This option:

- Retains the instance type used during live testing.
- Addresses the demonstrated pod capacity shortfall on paper.
- Increases maximum CPU and advertised memory capacity by 33%.
- Provides an estimated 11 spare pod slots.
- Remains within the existing node group's configured maximum of four.
- Adds approximately $7.97 in base infrastructure expenditure over 160 hours.

Trade-offs:

- Limited spare pod capacity.
- Continued dependency on CPU credits.
- Uneven worker distribution across three availability zones.
- Insufficient estimated pod capacity following a single worker failure.

### 11.2 Alternative option: three t3.large workers

Recommend three t3.large workers where greater operational headroom is prioritised and the additional expenditure is acceptable.

Compared with four t3.medium workers, this option provides:

- 50% greater advertised memory.
- Approximately 54% greater estimated pod capacity.
- 12.5% greater sustained CPU capacity.
- One fewer worker running DaemonSet workloads.
- Sufficient theoretical pod slots following a single worker failure.
- The ability to retain one worker per availability zone.

Trade-offs:

- 25% less maximum aggregate CPU capacity.
- Continued dependency on CPU credits.
- Approximately $14.69 higher base infrastructure expenditure over 160 hours than four t3.medium workers.
- Exceeds the existing runtime budget at the planned 160-hour duration.

### 11.3 AMD-based alternatives

Four t3a.medium workers and three t3a.large workers provide equivalent nominal CPU and memory specifications to their respective t3 counterparts at a lower estimated cost.

| Configuration | Estimated saving over 160 hours |
|---|---:|
| 4 x t3a.medium instead of 4 x t3.medium | $3.01 |
| 3 x t3a.large instead of 3 x t3.large | $4.51 |

These alternatives have not been tested and should be considered subject to team agreement.

### 11.4 Final position

The original three t3.medium worker configuration should not be accepted as sufficient for the complete projected platform.

Four t3.medium workers are the proposed budget-conscious option.

Three t3.large workers are the proposed higher-headroom option.

The respective t3a equivalents are lower-cost alternatives.

The final decision should be agreed with the team and coordinated with TEAMBRAVO-21.

No infrastructure or Terraform configuration was modified as part of this assessment.

## 12. Test reproducibility

### 12.1 Verify the cluster

```bash
kubectl config current-context

kubectl get nodes \
    -L node.kubernetes.io/instance-type,topology.kubernetes.io/zone
```

### 12.2 Capture baseline scheduling capacity

```bash
kubectl get nodes \
    -o custom-columns='NODE:.metadata.name,CPU:.status.allocatable.cpu,MEMORY:.status.allocatable.memory,PODS:.status.allocatable.pods'

kubectl describe nodes

kubectl get pods -A -o wide

kubectl get deployments,statefulsets,daemonsets -A
```

### 12.3 Run the scheduling test

Only introduce synthetic workloads for components that are not already represented by existing workloads.

If the cluster contains only the Kubernetes system components:

```bash
kubectl apply -f scripts/capacity-test/namespace.yaml

kubectl apply -f scripts/capacity-test/scheduling.yaml
```

Inspect the results:

```bash
kubectl get pods -n capacity-test -o wide

kubectl get deployments,daemonsets -n capacity-test

kubectl get pods -n capacity-test \
    -o custom-columns='PHASE:.status.phase' \
    --no-headers |
    sort |
    uniq -c

kubectl get events -n capacity-test \
    --field-selector reason=FailedScheduling

kubectl describe nodes
```

Remove the scheduling workloads before conducting the runtime test:

```bash
kubectl delete -f scripts/capacity-test/scheduling.yaml

kubectl get pods -n capacity-test
```

### 12.4 Capture runtime measurements

The following commands retrieve CPU usage in millicores and memory working set in MiB.

Use before the runtime test and during execution.

```bash
for node in $(kubectl get nodes -o jsonpath='{.items[*].metadata.name}'); do
    kubectl get --raw "/api/v1/nodes/$node/proxy/stats/summary" |
        jq '.node | {
            node: .nodeName,
            timestamp: .cpu.time,
            cpu_millicores: (.cpu.usageNanoCores / 1000000),
            memory_working_set_mib: (.memory.workingSetBytes / 1048576)
        }'
done
```

### 12.5 Run the controlled runtime test

Select a scenario based on available capacity.

| Scenario | CPU per pod | Memory allocation per pod | Duration |
|---|---:|---:|---:|
| Light | 200m | 512Mi | 5 minutes |
| Baseline | 400m | 1024Mi | 5 minutes |
| Burst | 1000m | 1536Mi | 10 minutes |

The burst scenario was used for this assessment.

```bash
TEST_START=$(date -u +%Y-%m-%dT%H:%M:%SZ)

echo "$TEST_START"

scripts/capacity-test/render-runtime.sh burst |
    kubectl apply -f -
```

Verify placement:

```bash
kubectl get pods -n capacity-test -o wide
```

Collect runtime measurements while all three test pods are running.

Verify completion:

```bash
kubectl wait -n capacity-test \
    --for=condition=complete \
    job/capacity-runtime-burst \
    --timeout=900s

kubectl get jobs,pods -n capacity-test

kubectl logs -n capacity-test \
    -l job-name=capacity-runtime-burst \
    --prefix=true
```

Check node conditions and warning events:

```bash
kubectl get nodes -o json |
    jq '.items[] | {
        node: .metadata.name,
        conditions: [
            .status.conditions[] |
            {type, status}
        ]
    }'

kubectl get events -n capacity-test \
    --field-selector type=Warning
```

### 12.6 Review CPU credit metrics

Retrieve the EC2 instance IDs from:

```bash
kubectl get nodes \
    -o custom-columns='NODE:.metadata.name,PROVIDER:.spec.providerID'
```

Review the `AWS/EC2` CloudWatch metrics for each instance:

- CPUCreditBalance.
- CPUSurplusCreditBalance.

Use a 300-second period and a time window covering the baseline, runtime test and completion.

### 12.7 Cleanup

Remove the temporary namespace after capturing all required evidence.

```bash
kubectl delete namespace capacity-test

kubectl get namespace capacity-test

kubectl get pods -A

kubectl get nodes
```

Coordinate infrastructure teardown separately with the team.

## 13. Cleanup verification

Following the live test:

- All synthetic scheduling workloads were removed.
- The runtime Job completed successfully.
- The capacity-test namespace was deleted.
- No test pods remained.
- All 11 Kubernetes system pods were Running.
- All three workers were Ready.
- No system container restarts were observed.

The shared EKS infrastructure remained available for other team members.

## 14. Limitations

- Synthetic scheduling workloads reproduce projected pod counts and resource requests, not real application behaviour.
- Runtime workloads reproduce controlled CPU and memory consumption independently of the full projected platform.
- Application replica counts and some platform resource requests remain provisional.
- Runtime measurements are point-in-time snapshots rather than continuous monitoring.
- Aggregate scheduling headroom does not guarantee that individual workloads can be placed successfully.
- CPU credit endurance was estimated rather than tested.
- Actual CPU surplus credit charges were not independently verified.
- The underlying cause of transient VPC CNI IP allocation failures was not established.
- Alternative worker configurations and failure scenarios were not tested.
- Cost estimates exclude some platform components and variable charges.
- This assessment does not establish production throughput, latency, high availability or sustained workload performance.

## 15. Acceptance criteria

| Requirement | Result |
|---|---|
| Evaluate three t3.medium workers as a test candidate | Complete |
| Calculate projected CPU and memory requirements | Complete |
| Conduct a small live test | Complete |
| Measure resource use | Complete |
| Check pending or failing pods | Complete |
| Record spare capacity | Complete |
| Record cost trade-offs | Complete |
| Recommend worker count and size | Complete |
| Remove temporary test workloads | Complete |

## Related tickets

- TEAMBRAVO-29: Worker capacity assessment.
- TEAMBRAVO-21: Shared EKS cluster.
- TEAMBRAVO-41: Argo CD.
- TEAMBRAVO-42: Shared application Helm chart.
