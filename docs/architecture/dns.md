# Project domain and Route 53 hosted zone

TEAMBRAVO-84. How the project domain's public DNS zone is owned and delegated. It also covers adopting a zone that already exists.

**Status:** `project_domain` is set to `project-hub.click`, the domain the team agreed on 22 December 2026. **The next foundation apply from `main` creates a chargeable public hosted zone** (see [Cost](#cost)); the registrant then points the domain at the zone's four name servers. No domain was bought for this change.

Before that apply, the registrant must confirm the three items in [Confirmations before the apply](#confirmations-before-the-apply).

## The domain

Checked on 22 December 2026 from the registry (RDAP), public resolvers and the shared AWS account. These checks cannot see inside another AWS account, so they do not prove who owns the domain or what records exist:

| Item | Value |
|---|---|
| Domain | `project-hub.click` |
| Registrar | Amazon Registrar (Route 53 Domains). It is **not** registered in the shared account `264724983119`; the team member who will update the name servers reports that it is in their AWS account |
| Registered / expires | 7 January 2026 / **7 January 2027** |
| DNSSEC | Not signed: the registry holds no DS record, so changing name servers cannot break validation |
| Delegation before this change | Four Route 53 name servers that refuse every query (a lame delegation), so public resolvers return SERVFAIL and nothing resolves publicly. This does not show that no records exist: a hosted zone with records may still exist elsewhere, for example in the registrant's account |
| Shared account before this change | No hosted zones, no reusable delegation sets, no registered domains |

The registrant keeps the registration, its renewal and the name server setting.

An earlier attempt to register `linklybravo.click` in the shared account failed on 20 December 2026 (Route 53 Domains operation status `FAILED`). An AWS Support case was opened about it and was last reported as pending. Nothing was registered in the shared account; `project-hub.click` replaces that name.

### Confirmations before the apply

The registrant confirms, and the confirmation is recorded in the PR or ticket:

1. **Ownership:** the domain is in their AWS account and may be used for the project (for example `aws route53domains get-domain-detail --region us-east-1 --domain-name project-hub.click --query '{NS:Nameservers[].Name,AutoRenew:AutoRenew,Expiry:ExpirationDate}'`, which leaves out contact details).
2. **Renewal:** auto-renew is on, or the domain is renewed, before 7 January 2027. Otherwise every project hostname stops resolving.
3. **Existing records:** whether any hosted zone for the domain exists in their account (`aws route53 list-hosted-zones-by-name --dns-name project-hub.click`) and which of its records, if any, must be kept. Records to keep are added to the new zone through a reviewed change before the name servers are switched.

## What Terraform manages

| Item | Where |
|---|---|
| Input `project_domain` (default `project-hub.click`) | `terraform/foundation/variables.tf` |
| Public hosted zone, created only when the domain is set | `terraform/modules/dns_zone`, called from `terraform/foundation/main.tf` |
| Outputs `project_zone_id`, `project_zone_arn`, `project_zone_name`, `project_zone_name_servers` | `terraform/foundation/outputs.tf` |

The zone is in **foundation**, not platform, so routine platform teardown never touches it. It also has:

- `prevent_destroy`: any plan that would delete the zone fails, including one that sets `project_domain` back to null.
- `force_destroy = false`: records are never deleted together with the zone.
- The four mandatory tags (`team=platform`, `service=dns`, `environment=shared`, `cost-centre=platform`).

The domain must be a lowercase name with no trailing dot. Reserved names such as `.test`, `.example`, `.invalid`, `.localhost` and `example.com` are rejected, because they can never be delegated.

## Ownership

| Who | Owns |
|---|---|
| Platform team | The hosted zone (through foundation Terraform) and the name servers it publishes |
| Registrant (team member) | The registration, its renewal and the name servers set at the registrar |
| ExternalDNS (TEAMBRAVO-85) | Only the service records it creates in this zone, marked by TXT ownership records. It is disabled until the hostname-ownership policy is enforced |
| Squads | Nothing directly. They request hostnames through GitOps Ingresses that follow the naming scheme |

Hostnames: prod `service.squad.domain`, dev `service.squad.dev.domain`. For the first service these are `link-api.links.project-hub.click` (prod) and `link-api.links.dev.project-hub.click` (dev). This change creates no records: ExternalDNS (TEAMBRAVO-85) creates them. Do not add records by hand in the console; any record not owned by ExternalDNS goes through a reviewed change.

## Creating the zone and delegating the domain

The domain is kept in Git (the `default` of `project_domain`), not in a `.tfvars` file: `.tfvars` files are not committed, and an apply without the value would plan to delete the zone. `prevent_destroy` would block that, but the apply would fail. Changing the domain later replaces the zone, which `prevent_destroy` also blocks; that needs its own reviewed plan.

1. **Apply foundation** as an administrator, from `main`, as in the [Terraform README](../../terraform/README.md#deploy-the-foundation). The plan must show exactly one resource to add, `module.dns_zone.aws_route53_zone.this[0]` for `project-hub.click`, with 0 to change and 0 to destroy, plus the four `project_zone_*` outputs. Anything else is a reason to stop.
2. **Read the name servers:**

   ```bash
   terraform -chdir=terraform/foundation output -json project_zone_name_servers
   ```

3. **Delegate:** the registrant replaces the domain's name servers with those four, in their own AWS account (Route 53 console: *Registered domains*, `project-hub.click`, *Edit name servers*), or:

   ```bash
   aws route53domains update-domain-nameservers --region us-east-1 \
     --domain-name project-hub.click \
     --nameservers Name=<ns-1> Name=<ns-2> Name=<ns-3> Name=<ns-4>
   aws route53domains get-operation-detail --region us-east-1 --operation-id <operation id>
   ```

   Do not enable DNSSEC as part of this step.
4. **Check delegation** from outside AWS:

   ```bash
   curl -s https://rdap.registry.click/rdap/domain/project-hub.click | jq '[.nameservers[].ldhName]'  # the registry lists the four new name servers
   dig +short NS project-hub.click @1.1.1.1    # the same four, from Cloudflare
   dig +short NS project-hub.click @8.8.8.8    # the same four, from Google
   dig SOA project-hub.click @<ns-1>           # an authoritative answer (flag aa) instead of REFUSED
   ```

   Resolvers that cached the old delegation follow the new one once their cached NS records expire, usually within hours and at most about 48 hours.
5. Then continue with ExternalDNS (TEAMBRAVO-85) and cert-manager (TEAMBRAVO-86). The temporary `.test` hostnames from TEAMBRAVO-83 are replaced in GitOps at that point.

## Adopting an existing zone

If a public hosted zone for the domain already exists in the shared account (for example created by hand), import it instead of creating a second one. Two zones for the same name give different name servers, and only the delegated one works. A zone in another AWS account cannot be imported. On 22 December 2026 the shared account had no zone for `project-hub.click`, so the first apply creates one.

1. Confirm the zone's owner and that the team may manage it. Check for records that other systems rely on, and list them in the PR.
2. Keep `project_domain` set to the zone's name and add a temporary import block in `terraform/foundation`:

   ```hcl
   import {
     to = module.dns_zone.aws_route53_zone.this[0]
     id = "<existing zone ID>"
   }
   ```

3. Plan as an administrator. The plan must show **1 to import** and no create or destroy. Tag or comment changes are acceptable; anything else is a reason to stop.
4. Apply, then remove the import block in a follow-up PR.

Existing records are kept: Terraform manages the zone, not its records.

## Cost

AWS list prices in December 2026:

| Item | Price | Paid by |
|---|---|---|
| Hosted zone | USD 0.50 per month (first 25 zones) | Shared account |
| Standard DNS queries | USD 0.40 per million | Shared account |
| `.click` renewal at Amazon Registrar | USD 3.00 per year | Registrant's account |

The zone and the registration continue after platform teardown and belong in the cost estimate.

## Not in scope

- DNSSEC signing (a possible follow-up).
- Moving the registration into the shared account (a possible follow-up, so the project does not depend on a personal AWS account).
- Private hosted zones.
- Any record or ExternalDNS permission (TEAMBRAVO-85).
- Hostname-ownership enforcement for Ingresses (its own ticket; a prerequisite for enabling ExternalDNS).

## Tests

Offline, with a mocked AWS provider (nothing is created):

```bash
cd terraform/modules/dns_zone
terraform init -backend=false
terraform test      # no domain: nothing planned, outputs null; domain: one public zone with tags; reserved names rejected

cd ../../foundation
terraform init -backend=false
terraform test      # the agreed domain plans its zone; a null domain plans none
```

Live checks after a domain exists (delegation, zone tags, `prevent_destroy`) belong in the platform integration checklist for TEAMBRAVO-81 to 86.
