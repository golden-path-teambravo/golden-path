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

Three t3.medium workers cannot accommodate the complete projected platform under the tested configuration using conventional VPC CNI secondary IP allocation.

The projected platform requires 53 pods, but the tested cluster provides only 51 allocatable pod slots.

Live scheduling tests confirmed this limitation:

- 42 synthetic pods were requested alongside 11 existing system pods.
- 40 synthetic pods successfully reached Running.
- Two synthetic pods remained Pending.
- All three workers reached their maximum pod capacity.
- 2065m of CPU and approximately 4557Mi of memory remained unrequested.

Pod density was the demonstrated scheduling bottleneck.

A separate ten-minute runtime test completed successfully on all three workers. The workers accommodated the controlled CPU and memory workload using accumulated CPU credits.

This demonstrates short-duration burst capability, not sustained production performance.

Three approaches have been evaluated to address the identified capacity constraint:

| Approach | Configuration | Estimated platform cost (160h) |
|---|---|---:|
| Increase pod IP capacity | 3 x t3.medium with prefix delegation | $74.27 |
| Horizontal scaling | 4 x t3.medium | $82.24 |
| Vertical scaling | 3 x t3.large | $96.93 |

The respective t3a configurations provide lower-cost alternatives.

Prefix delegation is the preferred option for further validation because it could address the demonstrated pod density constraint without increasing recurring EC2 worker expenditure.

However, prefix delegation does not increase available CPU or memory and therefore does not establish that three workers are sufficient for sustained operation of the complete platform.

Four t3.medium workers remain an alternative where additional compute capacity is required, but leave only $2.76 of the modelled $85 runtime budget after estimated ingress and observability costs.

Three t3.large workers provide greater memory and pod headroom but exceed the allocated runtime budget at the planned duration.

Alternative configurations have not been validated through live testing. The cost estimates remain provisional and exclude some usage-dependent expenditure.

The final worker configuration requires team agreement and validation before implementation.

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

### 5.2 Service inventory

The eight-service workload model is derived from the original
[Linkly company brief](../../linkly/company.md).

| Squad | Services | Count |
|---|---|---:|
| Links | `link-api`, `redirector` | 2 |
| Analytics | `click-worker`, `reports-api` | 2 |
| Accounts | `accounts-api` | 1 |
| Growth | `campaigns` | 1 |
| Integrations | `partner-api` | 1 |
| Mobile | `mobile-gateway` | 1 |
| **Total** | | **8** |

The assessment assumes that all eight existing services will eventually be onboarded onto the Golden Path platform.

Using one development replica and two production replicas per service:

| Environment | Services | Replicas per service | Total pods |
|---|---:|---:|---:|
| Development | 8 | 1 | 8 |
| Production | 8 | 2 | 16 |
| **Total** | | | **24** |

Replica counts and resource requests are based on the shared Helm chart defaults and production example. Individual services can override these values.

The relevant source files in the golden-path-gitops repository are:

- `charts/service/values.yaml`
- `charts/service/templates/deployment.yaml`
- `examples/hello-web/values-dev.yaml`
- `examples/hello-web/values-prod.yaml`

For example, `services/links/hello-web/values-dev.yaml` specifies two development replicas rather than the default one.

This represents a projected workload baseline, not a fixed platform requirement or a guarantee that every service has identical resource requirements.

### 5.3 Projected capacity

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
| 3 x t3.medium (prefix delegation) | 6 | 12 GiB | Up to 330 | 53 | Up to 277 |
| 3 x t3a.medium (prefix delegation) | 6 | 12 GiB | Up to 330 | 53 | Up to 277 |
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

Alternative pod capacities are theoretical estimates based on conventional VPC CNI secondary IP allocation, except where prefix delegation is explicitly specified.

Prefix delegation figures represent potential kubelet pod limits, not achievable workload capacity. CPU, memory and subnet address availability impose separate constraints.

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

### 9.3 VPC CNI prefix delegation

Prefix delegation is an alternative to increasing worker count or instance size when pod density is the primary scheduling constraint.

The live scheduling test demonstrated that the current workers exhausted their pod slots while retaining unrequested CPU and memory.

Prefix delegation could remove this scheduling constraint without increasing recurring EC2 worker expenditure.

#### Compatibility

| Requirement | Current configuration | Assessment |
|---|---|---|
| Nitro-based EC2 instances | t3.medium | Compatible |
| VPC CNI v1.9.0 or later | Previously observed v1.23.3 | Compatible |
| Operating system | Amazon Linux 2023 | Compatible |
| Node group | EKS managed node group | Compatible |
| AMI | EKS-managed standard AMI | Compatible |
| Private subnets | Three /24 subnets | Suitable in principle |
| Contiguous /28 blocks | Not verified | Validation required |
| Prefix delegation | Not explicitly enabled | Configuration change required |
| Existing kubelet pod limit | 17 per worker | Recalculation required |

#### Pod capacity calculation

Under conventional secondary IPv4 allocation, a t3.medium worker supports three network interfaces with six IPv4 address slots per interface.

The conventional maximum pod calculation is:

```text
3 x (6 - 1) + 2 = 17 pods
```

This matches the observed allocatable pod capacity.

With prefix delegation, each available secondary IPv4 slot can hold a /28 prefix containing 16 IPv4 addresses.

The theoretical networking-based calculation becomes:

```text
3 x (6 - 1) x 16 + 2 = 242 pods
```

This is not the recommended kubelet pod limit.

EKS managed node groups using EKS-managed AMIs have a maximum of 110 pods per node for instance types with fewer than 30 vCPUs.

| Resource | Current | Potential prefix delegation configuration |
|---|---:|---:|
| Pods per worker | 17 | Up to 110 |
| Workers | 3 | 3 |
| Cluster pod slots | 51 | Up to 330 |
| Projected workload | 53 | 53 |
| Spare pod slots | -2 | Up to 277 |

The actual kubelet configuration must be verified after provisioning.

These figures represent potential pod limits rather than demonstrated workload capacity. CPU and memory constraints would be encountered before reaching the theoretical pod limit.

#### Subnet requirements

The VPC uses 10.0.0.0/16 with three private /24 subnets.

| Availability zone | Private subnet | AWS-usable IPv4 addresses |
|---|---|---:|
| eu-west-2a | 10.0.10.0/24 | 251 |
| eu-west-2b | 10.0.11.0/24 | 251 |
| eu-west-2c | 10.0.12.0/24 | 251 |

Prefix delegation requires contiguous, aligned /28 address blocks.

The total number of available IPv4 addresses does not establish whether sufficient contiguous blocks are available.

Existing address allocations may fragment the available subnet space.

Subnet CIDR reservations should be considered if necessary to preserve contiguous address blocks for prefix allocation.

The existing subnet sizes appear suitable in principle, but contiguous prefix availability has not been verified.

#### Terraform implications

Prefix delegation could be enabled through the managed VPC CNI add-on configuration in `terraform/modules/eks/addons.tf`.

The existing network interface tagging configuration must be retained.

An illustrative configuration is:

```hcl
configuration_values = jsonencode({
  env = {
    ADDITIONAL_ENI_TAGS      = jsonencode(var.tags)
    ENABLE_PREFIX_DELEGATION = "true"
  }
})
```

This configuration is illustrative only. No Terraform changes were
made as part of the capacity assessment.

#### Migration considerations

Enabling prefix delegation does not automatically increase the configured kubelet pod limit on existing workers.

The current launch template does not explicitly override maxPods and uses an EKS-managed Amazon Linux 2023 AMI.

AWS recommends introducing new node groups when transitioning existing clusters to prefix delegation, rather than mixing secondary IPv4 and prefix allocations on existing workers.

If the simulation infrastructure is being recreated, enabling prefix delegation before worker provisioning may simplify adoption.

Any implementation should be coordinated with TEAMBRAVO-21 and validated through the platform deployment process.

#### Remaining constraints

Prefix delegation does not increase:

- Available CPU.
- Available memory.
- Sustained CPU baseline.
- CPU credit accumulation rate.

The measured three-worker configuration would retain its existing compute limitations.

Aggregate CPU and memory requests indicate potential scheduling headroom, but successful placement and sustained application performance have not been established.

#### Cost implications

Retaining three t3.medium workers would avoid the additional recurring EC2 expenditure associated with horizontal or vertical scaling.

Compared with the original base infrastructure estimates:

| Configuration | Estimated 160-hour base cost |
|---|---:|
| 3 x t3.medium with prefix delegation | $66.27 |
| 4 x t3.medium | $74.24 |
| 3 x t3.large | $88.93 |

Prefix delegation should therefore be evaluated before committing to additional worker expenditure.

Implementation and migration costs are not included.

#### References

- [AWS EKS: Prefix Mode for Linux](https://docs.aws.amazon.com/eks/latest/best-practices/prefix-mode-linux.html)
- [AWS EKS: Increase available IP addresses](https://docs.aws.amazon.com/eks/latest/userguide/cni-increase-ip-addresses-procedure.html)
- [AWS EKS: Create a managed node group](https://docs.aws.amazon.com/eks/latest/userguide/create-managed-node-group.html)

### 9.4 Additional service onboarding capacity

Pod capacity should be considered in terms of the number of
additional services that developers can onboard through the
Golden Path platform.

#### Resource requirements per service

Using the shared Helm chart defaults and production example:

| Environment | Replicas | CPU request per replica | Memory request per replica |
|---|---:|---:|---:|
| Development | 1 | 50m | 64Mi |
| Production | 2 | 100m | 128Mi |

Each additional service requires the following steady-state
resources:

| Resource | Requirement |
|---|---:|
| Pod slots | 3 |
| CPU requests | 250m |
| Memory requests | 320Mi |

These requirements exclude additional service-specific supporting
workloads and AWS resources.

#### Rolling-update capacity

The shared Deployment template does not explicitly override
the Kubernetes rolling-update strategy.

The default maxSurge value of 25% is rounded up to determine
the maximum number of additional pods during a rollout.

| Environment | Steady-state replicas | Surge pods | Temporary total |
|---|---:|---:|---:|
| Development | 1 | 1 | 2 |
| Production | 2 | 1 | 3 |
| **Total** | **3** | **2** | **5** |

If development and production rollouts overlap for a single service, the additional resource requirements are:

| Resource | Surge requirement |
|---|---:|
| Pod slots | 2 |
| CPU requests | 150m |
| Memory requests | 192Mi |

The capacity model reserves resources for one service undergoing overlapping development and production rollouts.

Concurrent rollouts involving multiple services would require additional headroom. Terminating pods may also temporarily consume resources beyond the calculated surge requirement.

#### Four t3.medium workers

The proposed four-worker configuration provides 68 estimated pod slots, of which 57 are required by the projected platform.

This leaves 11 estimated spare pod slots.

Without reserving rollout capacity:

```text
11 / 3 = 3 additional services, rounded down
```

Reserving two pod slots for one overlapping development and
production rollout:

```text
(11 - 2) / 3 = 3 additional services
```

| Additional services | Steady-state pods | Spare slots | Spare slots during one overlapping rollout |
|---:|---:|---:|---:|
| 0 | 57 | 11 | 9 |
| 1 | 60 | 8 | 6 |
| 2 | 63 | 5 | 3 |
| 3 | 66 | 2 | 0 |
| 4 | 69 | -1 | -3 |

Three additional services would theoretically fit, but would exhaust the available pod slots during one overlapping rollout.

A capacity review is recommended after onboarding two additional services, rather than waiting until the estimated pod capacity is exhausted.

This is a proposed review threshold, not an agreed platform scaling policy.

#### Impact of configurable replica counts

Individual services can override the default replica counts.

For example, a service using two development and two production replicas would require:

| Resource | Standard model | Two development replicas |
|---|---:|---:|
| Steady-state pods | 3 | 4 |
| CPU requests | 250m | 300m |
| Memory requests | 320Mi | 384Mi |
| Overlapping rollout surge pods | 2 | 2 |

For four medium workers with 11 spare pod slots:

| Service model | Additional services without surge reservation | Additional services with surge reservation |
|---|---:|---:|
| 1 dev + 2 prod replicas | 3 | 3 |
| 2 dev + 2 prod replicas | 2 | 2 |

The number of services that can be onboarded therefore depends on their actual resource requests and replica configurations.

#### Comparison of alternative configurations

The following estimates use three steady-state pods per additional service and reserve two pod slots for one overlapping development and production rollout.

| Configuration | Estimated spare pod slots | Additional services (pod slots only) |
|---|---:|---:|
| 3 x t3.medium | -2 | 0 |
| 4 x t3.medium | 11 | 3 |
| 4 x t3a.medium | 11 | 3 |
| 3 x t3.large | 52 | 16 |
| 3 x t3a.large | 52 | 16 |
| 3 x t3.medium with prefix delegation | Up to 277 | Up to 91 |
| 3 x t3a.medium with prefix delegation | Up to 277 | Up to 91 |

These figures represent theoretical pod-slot capacity only.

They do not establish that sufficient CPU, memory or subnet addresses are available to operate the corresponding number of services.

The prefix delegation figures particularly demonstrate why pod capacity must not be considered independently of compute capacity.

#### Compute constraints with prefix delegation

Retaining three t3.medium workers would retain approximately the same aggregate allocatable CPU and memory, assuming unchanged node resource reservations.

Based on the original measured capacity and projected workload:

| Resource | Projected headroom |
|---|---:|
| CPU requests | 1915m |
| Memory requests | 4301.44Mi |
| Potential spare pod slots | Up to 277 |

After reserving resources for one overlapping development and production rollout:

| Resource | Remaining headroom | Requirement per additional service | Theoretical additional services |
|---|---:|---:|---:|
| CPU requests | 1765m | 250m | 7 |
| Memory requests | 4109.44Mi | 320Mi | 12 |
| Pod slots | Up to 275 | 3 | Up to 91 |

Under these assumptions, aggregate CPU requests would become the theoretical limiting scheduling resource rather than pod density.

The CPU and memory estimates must be recalculated if the selected kubelet pod limit changes node resource reservations.

The actual number of additional services may be lower due to:

- Uneven workload distribution across workers.
- Actual CPU and memory consumption.
- Sustained CPU baseline and credit consumption.
- Concurrent deployments.
- Temporary Jobs and terminating pods.
- Changes to platform components and their resource requirements.

#### Scaling considerations

Capacity should be reviewed as additional services are onboarded and actual resource consumption becomes available through the observability stack.

Scaling decisions should consider:

- Allocatable and requested CPU.
- Allocatable and requested memory.
- Actual CPU and memory utilisation.
- Available pod slots.
- CPU credit balances.
- Rolling-update headroom.
- Pending pods and scheduling failures.
- Remaining infrastructure budget.

For four medium workers, a capacity review after onboarding two additional standard services is recommended.

For prefix delegation, CPU and memory constraints should be evaluated before establishing an equivalent onboarding threshold.

No additional service onboarding or rolling-update capacity tests were performed as part of this assessment.

## 10. Cost trade-offs

The estimated costs use previously collected On-Demand pricing for eu-west-2.

Base infrastructure includes:

- EKS control plane.
- EC2 worker instances.
- Worker root volumes.
- Estimated regional NAT gateway charges.
- Associated NAT public IPv4 charges.

The base infrastructure estimates exclude additional load balancers, additional storage, variable network charges and potential CPU surplus credit charges.

Estimated ingress and observability expenditure is considered separately in section 10.1.

| Configuration | Worker cost/hour | Base infrastructure/hour | 160-hour cost | Difference |
|---|---:|---:|---:|---:|
| 3 x t3.medium | $0.1416 | $0.4142 | $66.27 | - |
| 3 x t3a.medium | $0.1275 | $0.4001 | $64.02 | -$2.25 |
| 3 x t3.medium (prefix delegation) | $0.1416 | $0.4142 | $66.27 | $0.00 |
| 3 x t3a.medium (prefix delegation) | $0.1275 | $0.4001 | $64.02 | -$2.25 |
| 4 x t3.medium | $0.1888 | $0.4640 | $74.24 | +$7.97 |
| 4 x t3a.medium | $0.1700 | $0.4452 | $71.23 | +$4.96 |
| 3 x t3.large | $0.2832 | $0.5558 | $88.93 | +$22.66 |
| 3 x t3a.large | $0.2550 | $0.5276 | $84.42 | +$18.15 |
| 3 x m7i-flex.large | $0.3322 | $0.6048 | $96.77 | +$30.50 |
| 3 x m7i.large | $0.3497 | $0.6223 | $99.57 | +$33.30 |

Differences are relative to the original three t3.medium workers and are subject to rounding.

### 10.1 Additional platform infrastructure costs

The base infrastructure estimates do not represent the complete operational platform.

The planned architecture also requires an internet-facing Network Load Balancer (NLB) and observability components.

These components have not yet been provisioned. The following calculations use provisional assumptions for budget planning.

#### Network Load Balancer

The architecture requires one internet-facing NLB in front of the Traefik ingress controller.

The estimate assumes:

- One NLB operating across three availability zones.
- Three public IPv4 addresses.
- Average consumption of one Network Load Balancer Capacity Unit
  (NLCU).
- 160 hours of operation.

| Component | Estimated hourly cost | 160-hour cost |
|---|---:|---:|
| NLB | $0.02646 | $4.23 |
| Public IPv4 addresses | $0.01500 | $2.40 |
| NLCU consumption | $0.00600 | $0.96 |
| **Total** | **$0.04746** | **$7.59** |

Actual NLCU consumption depends on traffic characteristics and has not been measured.

#### Observability

The CPU and memory requirements for Prometheus, Grafana, Alertmanager and supporting components are already included in the worker capacity model.

Their compute costs should therefore not be counted separately.

Persistent storage may introduce additional EBS expenditure.

The following storage allocation is used for cost modelling only:

| Component | Assumed storage |
|---|---:|
| Prometheus | 10 GiB |
| Grafana | 5 GiB |
| Alertmanager | 5 GiB |
| **Total** | **20 GiB** |

Using the previously collected gp3 pricing of $0.0928 per GB-month and a 730-hour monthly budgeting convention:

```text
20 x $0.0928 / 730 x 160 = approximately $0.41
```

The storage allocation has not been agreed and does not prescribe the observability implementation.

The estimate assumes that volumes are provisioned for the same 160-hour period as the compute infrastructure. Retained volumes would continue to incur charges after worker termination.

#### Additional estimated expenditure

| Component | Estimated hourly cost | 160-hour cost |
|---|---:|---:|
| NLB | $0.02646 | $4.23 |
| NLB public IPv4 addresses | $0.01500 | $2.40 |
| NLCU consumption | $0.00600 | $0.96 |
| Observability storage | $0.00254 | $0.41 |
| **Total** | **$0.05000** | **$8.00** |

### 10.2 Revised platform runtime cost

The following comparison includes the base infrastructure and estimated additional ingress and observability expenditure.

| Configuration | Base cost (160h) | Revised hourly cost | Revised cost (160h) | Remaining $85 budget |
|---|---:|---:|---:|---:|
| 3 x t3.medium | $66.27 | $0.4642 | $74.27 | $10.73 |
| 3 x t3a.medium | $64.02 | $0.4501 | $72.02 | $12.98 |
| 3 x t3.medium (prefix delegation) | $66.27 | $0.4642 | $74.27 | $10.73 |
| 3 x t3a.medium (prefix delegation) | $64.02 | $0.4501 | $72.02 | $12.98 |
| 4 x t3.medium | $74.24 | $0.5140 | $82.24 | $2.76 |
| 4 x t3a.medium | $71.23 | $0.4952 | $79.23 | $5.77 |
| 3 x t3.large | $88.93 | $0.6058 | $96.93 | -$11.93 |
| 3 x t3a.large | $84.42 | $0.5776 | $92.42 | -$7.42 |
| 3 x m7i-flex.large | $96.77 | $0.6548 | $104.77 | -$19.77 |
| 3 x m7i.large | $99.57 | $0.6723 | $107.57 | -$22.57 |

The original three-worker configurations using conventional secondary IP allocation remain insufficient for the projected pod count, despite their lower estimated costs.

Prefix delegation does not introduce additional recurring EC2 worker expenditure when retaining the existing worker count and instance type.

Migration and implementation expenditure are excluded.

### 10.3 Runtime budget

The allocated infrastructure runtime budget is $85, with a planned runtime of 160 hours.

The maximum average hourly expenditure is therefore:

```text
$85 / 160 = $0.53125/hour
```

| Configuration | Estimated hourly cost | Maximum modelled runtime | Budget headroom at 160h |
|---|---:|---:|---:|
| 3 x t3.medium (prefix delegation) | $0.4642 | 183.1 hours | 12.6% |
| 3 x t3a.medium (prefix delegation) | $0.4501 | 188.8 hours | 15.3% |
| 4 x t3.medium | $0.5140 | 165.4 hours | 3.2% |
| 4 x t3a.medium | $0.4952 | 171.6 hours | 6.8% |
| 3 x t3.large | $0.6058 | 140.3 hours | -14.0% |
| 3 x t3a.large | $0.5776 | 147.2 hours | -8.7% |

Four t3.medium workers remain within the modelled runtime budget, but leave only $2.76 for additional expenditure.

Four t3a.medium workers provide greater budget headroom while retaining equivalent nominal compute specifications.

Three t3.large and three t3a.large workers exceed the allocated runtime budget at the planned 160-hour duration.

Retaining three t3.medium workers with prefix delegation would provide approximately $10.73 of remaining runtime budget, subject to successful implementation and validation.

These figures do not establish guaranteed affordability.

### 10.4 Remaining cost considerations

The following expenditure is excluded or dependent on future implementation and actual usage:

| Component | Cost consideration |
|---|---|
| NAT gateway | Variable data processing charges |
| Route 53 | Hosted zone and DNS query charges |
| ECR | Image storage and applicable data transfer |
| S3 | Terraform state and application storage |
| SQS | Queue requests |
| CloudWatch | Log ingestion, retention and additional metrics |
| EC2 | Potential CPU surplus credit charges |
| Networking | Applicable internet and inter-AZ data transfer |
| EBS | Additional volumes, snapshots and retained storage |

Ingress and observability configuration will be established through subsequent implementation tickets.

The cost model should be revisited once actual component configurations and consumption are available.

In particular, four t3.medium workers should not be considered comfortably within budget solely because their estimated runtime cost is below $85.

### 10.5 Pricing references

- [AWS Elastic Load Balancing pricing](https://aws.amazon.com/elasticloadbalancing/pricing/)
- [Amazon EBS pricing](https://aws.amazon.com/ebs/pricing/)
- [Amazon VPC pricing](https://aws.amazon.com/vpc/pricing/)
- [Amazon EC2 On-Demand pricing](https://aws.amazon.com/ec2/pricing/on-demand/)
- [Amazon EKS pricing](https://aws.amazon.com/eks/pricing/)

## 11. Recommendation

### 11.1 Preferred option for further validation: three t3.medium workers with prefix delegation

Evaluate VPC CNI prefix delegation before committing to additional
worker expenditure.

The live scheduling test demonstrated that pod density was the primary scheduling constraint, rather than aggregate CPU or memory requests.

This option:

- Retains the existing worker count and instance type.
- Potentially removes the demonstrated pod density constraint.
- Retains one worker per availability zone.
- Avoids additional recurring EC2 worker expenditure.
- Provides an estimated platform runtime cost of $74.27 over 160 hours.
- Retains approximately $10.73 of the allocated runtime budget.

Trade-offs:

- Does not increase CPU or memory capacity.
- Retains the existing sustained CPU baseline of 1200m.
- Remains dependent on CPU credits for sustained bursting.
- Requires sufficient contiguous /28 subnet address blocks.
- Requires changes to the VPC CNI configuration.
- Requires newly provisioned workers and verification of kubelet pod limits.
- Introduces additional implementation and migration considerations.

Prefix delegation is the preferred option for further investigation and validation, not a confirmed deployment recommendation.

Successful scheduling of the complete projected platform and acceptable runtime performance must be established before adoption.

### 11.2 Horizontal scaling option: four t3.medium workers

Four t3.medium workers remain a viable alternative where additional compute capacity is required or prefix delegation is unsuitable.

This option:

- Retains the instance type used during live testing.
- Addresses the demonstrated pod capacity shortfall on paper.
- Increases maximum CPU and advertised memory capacity by 33%.
- Increases the sustained CPU baseline from 1200m to 1600m.
- Provides an estimated 11 spare pod slots.
- Remains within the existing node group's configured maximum of four.
- Does not require changing the VPC CNI allocation mode.

Trade-offs:

- Adds approximately $7.97 in recurring base infrastructure expenditure over 160 hours.
- Estimated platform runtime cost increases to $82.24.
- Leaves only $2.76 of the allocated runtime budget.
- Provides limited capacity for additional services and rolling updates.
- Retains dependency on CPU credits.
- Introduces uneven worker distribution across three availability zones.
- Provides insufficient estimated pod capacity following a single worker failure.

This option remains within the modelled runtime budget but cannot be considered comfortably affordable until outstanding expenditure is accounted for.

### 11.3 Vertical scaling option: three t3.large workers

Three t3.large workers provide greater memory and pod headroom where additional expenditure is acceptable.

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
- Approximately $14.69 higher infrastructure expenditure over 160 hours than four t3.medium workers.
- Estimated platform runtime cost of $96.93 over 160 hours.
- Exceeds the allocated runtime budget by $11.93.

This configuration should be considered if workload requirements justify the additional memory and pod capacity and the team agrees to revise the budget or reduce the planned runtime.

### 11.4 AMD-based alternatives

The respective t3a configurations provide equivalent nominal CPU and memory specifications at lower estimated On-Demand prices.

| Configuration | Estimated saving over 160 hours |
|---|---:|
| 3 x t3a.medium instead of 3 x t3.medium | $2.25 |
| 4 x t3a.medium instead of 4 x t3.medium | $3.01 |
| 3 x t3a.large instead of 3 x t3.large | $4.51 |

Four t3a.medium workers provide an estimated platform runtime cost of $79.23, leaving $5.77 of the allocated runtime budget.

Three t3a.medium workers with prefix delegation would provide an estimated platform runtime cost of $72.02, leaving $12.98.

The AMD-based configurations have not been tested. Equivalent nominal specifications do not establish identical workload performance.

These alternatives should be considered subject to team agreement and validation.

### 11.5 Recommendation comparison

| Configuration | Primary benefit | Estimated platform cost (160h) | Budget remaining |
|---|---|---:|---:|
| 3 x t3.medium with prefix delegation | Increased pod capacity without additional compute | $74.27 | $10.73 |
| 3 x t3a.medium with prefix delegation | Lower-cost prefix delegation alternative | $72.02 | $12.98 |
| 4 x t3.medium | Additional aggregate compute capacity | $82.24 | $2.76 |
| 4 x t3a.medium | Lower-cost horizontal scaling | $79.23 | $5.77 |
| 3 x t3.large | Greater memory and pod headroom | $96.93 | -$11.93 |
| 3 x t3a.large | Lower-cost vertical scaling | $92.42 | -$7.42 |

All alternative configurations remain unvalidated.

The cost estimates include modelled ingress and observability expenditure but exclude the outstanding costs identified in section 10.4.

### 11.6 Final position

The original three t3.medium worker configuration using conventional secondary IP allocation should not be accepted as sufficient for the complete projected platform.

The recommended decision sequence is:

1. Evaluate prefix delegation feasibility while retaining the existing three t3.medium workers.
2. Consider horizontal scaling if additional CPU or memory capacity is required, or if prefix delegation is unsuitable.
3. Consider vertical scaling if greater memory and pod headroom justify the additional expenditure.
4. Consider the respective AMD-based configurations to reduce costs.
5. Validate the selected configuration and reassess affordability against the complete deployed platform.

The final worker configuration must be agreed with the team and coordinated with TEAMBRAVO-21.

No infrastructure or Terraform configuration was modified as part of this assessment.

## 12. Test reproducibility

### 12.1 Prerequisites

The following tools are required to reproduce the assessment.

| Tool | Requirement | Reference environment version |
|---|---|---|
| Bash | Bash-compatible execution environment | 5.3.9 |
| yq | Mike Farah's Go-based implementation, v4 | v4.53.3 |
| jq | JSON processing | 1.8.1 |
| kubectl | Version compatible with the target cluster | v1.37.3 |
| AWS CLI | AWS CLI v2 | v2.43.3 |

The listed versions were recorded during PR review and represent the reference environment rather than mandatory exact versions.

The runtime rendering script requires Mike Farah's yq v4. Other implementations of yq are not supported by the script.

Reference: [Mike Farah's yq](https://github.com/mikefarah/yq).

Verify the installed tools:

```bash
bash --version
yq --version
jq --version
kubectl version --client
aws --version
```

The runtime rendering script explicitly checks that yq is available and that the expected implementation and major
version are installed.

The prerequisite check was validated through:

- Bash syntax validation.
- Successful rendering using a supported yq implementation.
- Simulated absence of yq.
- Verification of the missing dependency error message.
- Verification of exit status 1.

The incompatible-version rejection was reviewed but was not executed against an alternative yq implementation.

The operator must also have authorised access to:

- The project AWS account.
- The linkly-eks Kubernetes cluster.
- Kubernetes workload creation and deletion.
- The kubelet Summary API through the Kubernetes API server.
- EC2 CloudWatch metrics.

### 12.2 Preflight safety checks

The scheduling test intentionally exhausts available pod slots. The runtime test intentionally consumes worker CPU and memory.

Namespace isolation does not prevent resource contention with other workloads on the same workers.

Coordinate an agreed testing window with the platform team before creating any test resources.

These checks must be completed before starting the assessment.

#### Verify AWS identity

```bash
aws sts get-caller-identity
```

Confirm that the account and identity correspond to the authorised project AWS environment.

#### Verify the target EKS cluster

```bash
aws eks describe-cluster \
    --name linkly-eks \
    --region eu-west-2 \
    --query 'cluster.{Name:name,Endpoint:endpoint,Status:status}' \
    --output table
```

The expected cluster is linkly-eks in eu-west-2, with an ACTIVE status.

Inspect the active Kubernetes context and API endpoint:

```bash
kubectl config current-context

kubectl config view --minify \
    -o jsonpath='{.clusters[0].cluster.server}'

echo
```

The active Kubernetes API endpoint must match the endpoint returned by AWS.

Do not proceed if the cluster identity cannot be verified.

#### Verify worker configuration and health

```bash
kubectl get nodes \
    -L node.kubernetes.io/instance-type,topology.kubernetes.io/zone
```

For reproduction of the original assessment, confirm:

- Three t3.medium workers.
- Workers distributed across eu-west-2a, eu-west-2b and eu-west-2c.
- All workers are Ready.

Inspect node conditions:

```bash
kubectl get nodes -o json |
    jq '.items[] | {
        node: .metadata.name,
        conditions: [
            .status.conditions[] |
            {type, status}
        ]
    }'
```

Do not proceed if any worker reports MemoryPressure, DiskPressure or PIDPressure.

If the worker configuration differs from the original test configuration, recalculate the expected capacity before testing.

#### Verify existing workloads

```bash
kubectl get pods -A -o wide

kubectl get deployments,statefulsets,daemonsets,jobs,cronjobs -A
```

For reproduction of the original assessment, only the expected Kubernetes system components should be present:

- VPC CNI.
- CoreDNS.
- kube-proxy.
- EKS Pod Identity Agent.

The original baseline contained 11 system pods across three workers.

Do not proceed if application workloads, additional platform components or other team testing workloads are present.

Existing workloads must not be removed or scaled down merely to satisfy the capacity test prerequisites.

#### Verify test namespace availability

```bash
kubectl get namespace capacity-test
```

The expected result is:

```text
Error from server (NotFound): namespaces "capacity-test" not found
```

If the namespace already exists, stop and establish its ownership and purpose before proceeding.

Do not delete or reuse an existing namespace without authorisation.

Authentication, authorisation and connectivity errors must not be interpreted as confirmation that the namespace
does not exist.

#### Stop conditions

Do not start the capacity tests if:

- A testing window has not been agreed with the team.
- The AWS account or Kubernetes cluster identity is incorrect.
- The expected worker configuration cannot be verified.
- Any worker is not Ready or reports resource pressure.
- Application or additional platform workloads are present.
- The capacity-test namespace already exists.
- Another team member is deploying or testing workloads.
- Required tools or permissions are unavailable.

Recheck workload activity immediately before creating the temporary test namespace.

If unexpected workloads appear or node health deteriorates during testing, stop the test and remove only the resources created by the current assessment.

### 12.3 Capture baseline scheduling capacity

```bash
kubectl get nodes \
    -o custom-columns='NODE:.metadata.name,CPU:.status.allocatable.cpu,MEMORY:.status.allocatable.memory,PODS:.status.allocatable.pods'

kubectl describe nodes

kubectl get pods -A -o wide

kubectl get deployments,statefulsets,daemonsets -A
```

### 12.4 Run the scheduling test

Proceed only after completing all preflight safety checks in section 12.2.

The original scheduling test is designed for the three-worker cluster containing only the expected Kubernetes system components.

Do not apply the complete synthetic workload manifest to a cluster containing existing application or additional platform workloads.

Create the temporary namespace and deploy the scheduling workloads:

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

### 12.5 Capture runtime measurements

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

### 12.6 Run the controlled runtime test

Before starting the runtime test, confirm that all synthetic scheduling workloads have been removed and that no unexpected application or platform workloads have appeared.

The capacity-test namespace must belong to the current assessment.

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

### 12.7 Review CPU credit metrics

Retrieve the EC2 instance IDs from:

```bash
kubectl get nodes \
    -o custom-columns='NODE:.metadata.name,PROVIDER:.spec.providerID'
```

Review the `AWS/EC2` CloudWatch metrics for each instance:

- CPUCreditBalance.
- CPUSurplusCreditBalance.

Use a 300-second period and a time window covering the baseline, runtime test and completion.

### 12.8 Cleanup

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

### 14.1 Workload modelling

- Synthetic scheduling workloads reproduce projected pod counts and resource requests, not real application behaviour.
- Runtime workloads reproduce controlled CPU and memory consumption independently of the complete projected platform.
- Application replica counts and resource requests are based on the shared Helm chart defaults and production example.
- Individual services may override these values.
- Some platform resource requests remain provisional.
- Aggregate scheduling headroom does not guarantee successful placement of individual workloads.

### 14.2 Runtime measurements

- Runtime measurements are point-in-time snapshots rather than continuous monitoring.
- CPU credit endurance was estimated rather than tested.
- Actual CPU surplus credit charges were not independently verified.
- The underlying cause of transient VPC CNI IP allocation failures was not established.
- Sustained production performance has not been established.

### 14.3 Alternative configurations

- Alternative worker counts and instance types were not live-tested.
- Prefix delegation feasibility was assessed through configuration review and AWS documentation rather than implementation.
- Contiguous /28 subnet prefix availability remains unverified.
- Actual kubelet pod limits following prefix delegation remain unverified.
- Changes to kubelet pod limits may affect allocatable resources.
- Theoretical pod capacity does not establish achievable workload capacity.
- Single-worker failure scenarios were not tested.

### 14.4 Service onboarding

- Additional service capacity is calculated using the example application replica and resource request configuration.
- Rolling-update calculations reserve capacity for one service undergoing overlapping development and production rollouts.
- Concurrent deployments, terminating pods, temporary Jobs and additional platform workloads may require greater headroom.
- Additional service onboarding and rolling-update scenarios were not live-tested.
- The proposed capacity review threshold is not an agreed platform scaling policy.

### 14.5 Cost estimates

- Ingress and observability components had not been provisioned when the revised cost model was prepared.
- NLCU consumption and observability storage requirements are provisional assumptions.
- Storage estimates assume the same provisioned duration as the compute infrastructure.
- Some supporting AWS services and usage-dependent charges remain excluded.
- Prefix delegation implementation and migration expenditure is excluded.
- Estimated runtime costs do not establish guaranteed affordability.

This assessment provides worker sizing evidence for the Golden Path simulation. It does not establish production
throughput, latency, high availability or sustained workload performance.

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

## 16. Prefix delegation validation — TEAMBRAVO-107

**Test date:** 25 December 2026

**Ticket:** [TEAMBRAVO-107](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-107/)

**Implementation:** [golden-path PR #119](https://github.com/golden-path-teambravo/golden-path/pull/119)

**Deployment:** [Terraform Apply run 51818145725](https://github.com/golden-path-teambravo/golden-path/actions/runs/51818145725)

### Configuration and migration

Prefix delegation was enabled through the Terraform-managed VPC CNI
add-on before provisioning a fresh cluster.

No existing workers required migration. The managed node group retained
three t3.medium workers using the EKS-managed Amazon Linux 2023 AMI.

EKS automatically configured 110 allocatable pod slots per worker.
No custom AMI or explicit kubelet override was required.

- ENABLE_PREFIX_DELEGATION: true.
- WARM_PREFIX_TARGET: 1.
- Cluster pod slots: increased from 51 to 330.
- IPv4 /28 prefixes successfully assigned in all three private subnets.
- CoreDNS and application pods received addresses from those prefixes.

### Workload baseline

Argo CD, platform controllers, monitoring and the deployed dev/prod demo
applications were running.

All 13 Argo CD Applications reported Synced and Healthy before testing.
The baseline contained 45 Running pods, distributed 14/15/16 across
the workers, leaving 285 pod slots.

Alertmanager initially failed to start because slack-webhooks was
missing after the rebuild. Restoring the Secret resolved the mount
failure. This was unrelated to prefix allocation.

### Rolling deployment

A controlled restart of links-prod/hello-web-service began at
17:43:20 UTC.

The Deployment had two replicas, maxSurge 25% and maxUnavailable 25%,
allowing one surge pod and zero unavailable replicas.

Each application pod requested 100m CPU and 128Mi memory.

The rollout completed successfully. Both replacement pods were Ready
with zero restarts. All workers remained Ready.

Captured warning events showed temporary startup readiness failures.
No IP allocation or scheduling failures appeared in the captured
rollout events.

A PodSecurity warning identified existing workload security-context
gaps. It did not block admission and requires separate follow-up.

### Post-rollout request headroom

| Worker subnet | CPU requests | CPU headroom | Memory requests | Memory headroom |
|---|---:|---:|---:|---:|
| 10.0.10.0/24 | 825m | 1105m | 1318Mi | 1975.82Mi |
| 10.0.11.0/24 | 900m | 1030m | 1222Mi | 2071.81Mi |
| 10.0.12.0/24 | 980m | 950m | 1792Mi | 1501.81Mi |
| Total | 2705m | 3085m | 4332Mi | 5549.44Mi |

All workers reported MemoryPressure, DiskPressure and PIDPressure False.

### Rollback

For this simulation's teardown/rebuild workflow:

1. Coordinate a maintenance window with the team.
2. Revert the prefix-delegation configuration through a reviewed PR.
3. Retire the prefix-enabled workers through the approved teardown
   workflow before provisioning replacement workers.
4. Provision fresh workers using the reverted configuration.
5. Verify actual pod limits, CNI health, IP allocation and workloads.

Do not treat disabling prefix delegation on running workers as a
complete rollback. Existing prefixes and worker bootstrap settings
require coordinated replacement.

The previous configuration provided only 17 pod slots per worker.
Reassess workload placement and rollout headroom before restoring it.

Rollback was documented but not executed.

### Limitations

- The live baseline differs from the original projected eight-service
  platform and does not establish capacity for that complete workload.
- Continuous availability and peak surge count were not captured.
- The restart tested replacement pods using the existing image.
- Request headroom is not measured runtime utilisation.
- Sustained load, concurrent rollouts and worker failure were not tested.
- 330 pod slots do not establish achievable workload capacity.

## Related tickets

- [TEAMBRAVO-29](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-29/): Worker capacity assessment.
- [TEAMBRAVO-21](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-21/): Shared EKS cluster.
- [TEAMBRAVO-41](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-41/): Argo CD.
- [TEAMBRAVO-42](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-42/): Shared application Helm chart.
- [TEAMBRAVO-83](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-83/): Traefik and Network Load Balancer.
- [TEAMBRAVO-84](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-84/): Route 53.
- [TEAMBRAVO-85](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-85/): Automatic DNS configuration.
- [TEAMBRAVO-87](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-87/), [TEAMBRAVO-88](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-88/), [TEAMBRAVO-89](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-89/) and [TEAMBRAVO-90](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-90/): Observability implementation.
- [TEAMBRAVO-107](https://pilot-program.coderco.io/production-simulation/browse/TEAMBRAVO-107/): Enable prefix delegation and test pod capacity.
