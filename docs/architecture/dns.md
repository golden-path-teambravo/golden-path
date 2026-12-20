# Project domain and Route 53 hosted zone

TEAMBRAVO-84. How the project domain's public DNS zone is owned and delegated. It also covers supplying the domain once one is chosen, and adopting a zone that already exists.

**Status:** no domain yet. The AWS account has no hosted zones and no registered domains (checked before this change). Until `project_domain` is set, Terraform creates nothing and every zone output is null or empty. **No domain is invented here, and none may be bought without approval.**

## What Terraform manages

| Item | Where |
|---|---|
| Input `project_domain` (default `null`) | `terraform/foundation/variables.tf` |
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
| Platform team | The hosted zone (through foundation Terraform), the delegation, the domain's registrar account and its renewal |
| ExternalDNS (TEAMBRAVO-85) | Only the service records it creates in this zone, marked by TXT ownership records. It is disabled until the hostname-ownership policy is enforced |
| Squads | Nothing directly. They request hostnames through GitOps Ingresses that follow the naming scheme |

Hostnames: prod `service.squad.domain`, dev `service.squad.dev.domain` (for example `hello-web.links.dev.<domain>`). Do not add records by hand in the console; any record not owned by ExternalDNS goes through a reviewed change.

## Supplying the domain later

1. **Choose the domain** (an existing team domain if available; otherwise compare affordable options) and get approval for any purchase. Registration is a manual, approved step, not Terraform.
2. **Set the domain in a reviewed PR:** change the `default` of `project_domain` in `terraform/foundation/variables.tf` from `null` to the domain. Keep it in Git rather than in a `.tfvars` file: `.tfvars` files are not committed, and an apply without the value would plan to delete the zone. `prevent_destroy` would block that, but the apply would fail.
3. **Apply foundation** as an administrator, from `main`, as in the [Terraform README](../../terraform/README.md#deploy-the-foundation). The plan must show exactly one `aws_route53_zone` to create and no other changes.
4. **Delegate:** copy `terraform -chdir=terraform/foundation output project_zone_name_servers` into the registrar's name server settings (or, for a subdomain of a domain hosted elsewhere, add an `NS` record set in the parent zone).
5. **Check delegation** from outside AWS:

   ```bash
   dig +short NS <domain> @1.1.1.1      # must list the four Route 53 name servers
   ```

   Delegation can take up to the parent zone's NS TTL (often 24–48 hours for top-level domains).
6. Then continue with ExternalDNS (TEAMBRAVO-85) and cert-manager (TEAMBRAVO-86). The temporary `.test` hostnames from TEAMBRAVO-83 are replaced in GitOps at that point.

## Adopting an existing zone

If a public hosted zone for the domain already exists (for example created by hand, or in use for another purpose), import it instead of creating a second one. Two zones for the same name give different name servers, and only the delegated one works.

1. Confirm the zone's owner and that the team may manage it. Check for records that other systems rely on, and list them in the PR.
2. Set `project_domain` (step 2 above) and add a temporary import block in `terraform/foundation`:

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

A hosted zone costs a monthly fee plus DNS queries; the domain has a yearly registration fee. Both continue after platform teardown and should be included in the cost estimate.

## Not in scope

- DNSSEC signing (a possible follow-up once the domain is chosen).
- Private hosted zones.
- Any record or ExternalDNS permission (TEAMBRAVO-85).
- Hostname-ownership enforcement for Ingresses (its own ticket; a prerequisite for enabling ExternalDNS).

## Tests

Offline, with a mocked AWS provider (nothing is created):

```bash
cd terraform/modules/dns_zone
terraform init -backend=false
terraform test      # no domain: nothing planned, outputs null; domain: one public zone with tags; reserved names rejected
```

Live checks after a domain exists (delegation, zone tags, `prevent_destroy`) belong in the platform integration checklist for TEAMBRAVO-81 to 86.
