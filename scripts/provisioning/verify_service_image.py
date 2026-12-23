"""Verify service image provenance before proposing a GitOps update."""

import re

SHA = re.compile(r"[a-f0-9]{40}")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")

REPOSITORY = re.compile(
    r"golden-path-teambravo@([0-9]+)/"
    r"([a-z0-9]+(?:-[a-z0-9]+)*)@([0-9]+)"
)

AWS_ACCOUNT_ID = "264724983119"


def require(condition, message):
    """Reject an image when a required verification check fails."""
    if not condition:
        raise ValueError(message)


def verify_service_image(
    *,
    service,
    manifest,
    main_sha,
    workflow_id,
    run,
    latest_run,
    jobs,
    image,
    approved_publish_shas,
):
    """Return the verified ECR digest or reject the candidate."""

    identity = REPOSITORY.fullmatch(
        manifest.get("github_repository", "")
    )

    require(identity is not None, "Invalid repository identity")

    owner_id, repository_name, repository_id = identity.groups()

    require(
        repository_name == service,
        "Repository does not match service",
    )

    repository = run.get("repository") or {}
    head_repository = run.get("head_repository") or {}

    require(
        repository.get("id") == int(repository_id)
        and head_repository.get("id") == int(repository_id)
        and (repository.get("owner") or {}).get("id") == int(owner_id)
        and repository.get("fork") is False,
        "Unapproved source repository",
    )

    require(
        run.get("head_branch") == "main",
        "Source branch is not main",
    )

    require(
        SHA.fullmatch(main_sha) is not None
        and run.get("head_sha") == main_sha,
        "Source commit is stale or invalid",
    )

    require(
        run.get("event") in ("push", "workflow_dispatch"),
        "Unapproved workflow event",
    )

    require(
        run.get("workflow_id") == workflow_id,
        "Unexpected publishing workflow",
    )

    require(
        run.get("status") == "completed"
        and run.get("conclusion") == "success",
        "Publishing workflow did not succeed",
    )

    run_id = run.get("id")
    attempt = run.get("run_attempt")

    require(
        type(run_id) is int
        and run_id > 0
        and type(attempt) is int
        and attempt > 0,
        "Invalid workflow run identity",
    )

    require(
        latest_run.get("id") == run_id
        and latest_run.get("run_attempt") == attempt,
        "Publishing run has been superseded",
    )

    publish_workflow = (
        "golden-path-teambravo/golden-path/"
        ".github/workflows/reusable-publish.yml"
    )

    require(
        any(
            workflow.get("path", "").split("@", 1)[0]
            == publish_workflow
            and workflow.get("sha") in approved_publish_shas
            for workflow in run.get("referenced_workflows") or []
        ),
        "Approved reusable publishing workflow not found",
    )

    require(
        any(
            job.get("name") == "publish / Publish Accepted Image"
            and job.get("status") == "completed"
            and job.get("conclusion") == "success"
            for job in jobs
        ),
        "Image publishing job did not succeed",
    )

    expected_tag = f"{main_sha}-{run_id}-{attempt}"

    require(
        image.get("registryId") == AWS_ACCOUNT_ID
        and image.get("repositoryName") == f"linkly/{service}",
        "Unexpected ECR repository",
    )

    require(
        expected_tag in (image.get("imageTags") or []),
        "ECR image does not match the publishing run",
    )

    digest = image.get("imageDigest", "")

    require(
        DIGEST.fullmatch(digest) is not None,
        "Invalid image digest",
    )

    return digest
