# EKS network interface tags

The VPC CNI creates network interfaces for pod networking. Tags on the EKS
add-on do not automatically reach those interfaces. `ADDITIONAL_ENI_TAGS`
passes the module's tags to the CNI, including `team`, `service`, `environment`
and `cost-centre`.

The outer `jsonencode` is the managed add-on configuration. The inner
`jsonencode` supplies the JSON string required by `ADDITIONAL_ENI_TAGS`.

## Check after deployment

1. Review the platform plan. This change should update the VPC CNI add-on
   configuration without replacing the cluster or worker nodes.
2. Apply the approved plan through the platform pipeline during a team testing
   window. Updating the add-on configuration rolls out the `aws-node` pods.
3. Check that `vpc-cni` is `ACTIVE`, all `aws-node` pods are healthy and a test
   application still starts and connects successfully.
4. Inspect the network interfaces attached to the worker nodes. Confirm all four
   required tags are present, including the interfaces previously missing tags.
   Do not delete interfaces or recycle nodes just to test tagging.
5. Run another platform plan and confirm there are no changes.

Reference: [VPC CNI additional ENI tags](https://github.com/aws/amazon-vpc-cni-k8s#additional_eni_tags-v160).
