"""Supply-chain and privilege-separation guards for ``wiki-deploy.yml``.

``wiki-deploy.yml`` deploys to Cloudflare Pages with production credentials
scoped to ``environment: wiki-production``. The build steps (Python dependency
install, Alpha Library generation, docs prerendering) must stay isolated in a
secret-free ``build`` job with hash-verified dependencies, while ``deploy``
must only install the lockfile-verified Wrangler from ``tools/wiki/`` (with
``--ignore-scripts``) and upload the prebuilt site artifact.

These tests are offline and inspect the workflow and lockfile as data.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "wiki-deploy.yml"
_WIKI_PACKAGE_JSON = _REPO_ROOT / "tools" / "wiki" / "package.json"
_WIKI_PACKAGE_LOCK = _REPO_ROOT / "tools" / "wiki" / "package-lock.json"
_EXPECTED_SPARSE_PATHS = {
    "tools/wiki/package.json",
    "tools/wiki/package-lock.json",
}
_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_SECRET_REF_RE = re.compile(r"\bsecrets\b")


def _workflow() -> dict:
    parsed = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict), "wiki-deploy.yml did not parse as a mapping"
    return parsed


def _triggers(parsed: dict) -> dict:
    # PyYAML parses a bare `on:` key as the boolean True.
    return parsed[True] if True in parsed else parsed["on"]


def _run_commands(job: dict) -> list[str]:
    return [str(step["run"]) for step in job["steps"] if "run" in step]


def _shell_segments(job: dict) -> list[str]:
    segments: list[str] = []
    for script in _run_commands(job):
        for line in script.splitlines():
            for seg in re.split(r"\s*(?:&&|\|\||;|\|)\s*", line):
                stripped = seg.strip()
                if stripped and not stripped.startswith("#"):
                    segments.append(stripped)
    return segments


def _uses_steps(job: dict, prefix: str) -> list[dict]:
    return [
        step for step in job["steps"]
        if str(step.get("uses", "")).startswith(prefix)
    ]


def _has_secret_ref(obj: object) -> bool:
    return bool(_SECRET_REF_RE.search(yaml.safe_dump(obj)))


def test_wiki_deploy_triggers_only_on_push_to_main() -> None:
    """Production wiki deployment must never trigger on pull requests."""
    triggers = _triggers(_workflow())
    assert set(triggers.keys()) == {"push"}, (
        f"wiki-deploy.yml must trigger only on push, got {sorted(triggers.keys())!r}"
    )
    assert triggers["push"].get("branches") == ["main"]


def test_wiki_deploy_splits_secret_free_build_and_production_deploy() -> None:
    """Build and deploy must be separate jobs connected via a same-run artifact."""
    jobs = _workflow()["jobs"]
    assert "build" in jobs, "secret-free build job is missing"
    assert "deploy" in jobs, "deploy job is missing"

    build = jobs["build"]
    deploy = jobs["deploy"]

    needs = deploy.get("needs")
    needs_list = [needs] if isinstance(needs, str) else list(needs or [])
    assert "build" in needs_list, f"deploy must depend on build, got needs={needs!r}"
    assert deploy.get("environment") == "wiki-production"

    upload_steps = _uses_steps(build, "actions/upload-artifact@")
    download_steps = _uses_steps(deploy, "actions/download-artifact@")
    assert len(upload_steps) == 1, "build must upload the built wiki site artifact"
    assert len(download_steps) == 1, "deploy must download the built wiki site artifact"

    upload_with = upload_steps[0].get("with") or {}
    download_with = download_steps[0].get("with") or {}
    assert upload_with.get("name") and upload_with.get("name") == download_with.get("name")
    assert upload_with.get("path") == "wiki"
    assert upload_with.get("if-no-files-found") == "error"
    assert download_with.get("path") == "wiki"
    for forbidden in ("run-id", "repository", "github-token"):
        assert forbidden not in download_with, (
            f"download-artifact must stay scoped to the current run (found {forbidden!r})"
        )


def test_build_job_has_no_secrets_environment_or_write_permissions() -> None:
    """Dependency install and site generation must never run with deploy secrets."""
    parsed = _workflow()
    assert not _has_secret_ref(parsed.get("env") or {}), (
        "workflow-level env must not expose secrets to build or non-deploy steps"
    )
    build = parsed["jobs"]["build"]
    assert "environment" not in build, "build job must not attach a deployment environment"
    assert build.get("permissions") == {"contents": "read"}, (
        f"build job permissions must be read-only, got {build.get('permissions')!r}"
    )
    assert not _has_secret_ref(build), "build job must not reference any secrets"


def test_every_checkout_disables_persisted_credentials() -> None:
    """No checkout step in wiki-deploy.yml may persist git credentials on disk."""
    jobs = _workflow()["jobs"]
    checkout_count = 0
    for job_name, job in jobs.items():
        for step in _uses_steps(job, "actions/checkout@"):
            checkout_count += 1
            with_cfg = step.get("with") or {}
            assert with_cfg.get("persist-credentials") is False, (
                f"{job_name}: actions/checkout must set persist-credentials: false"
            )
            if job_name == "deploy":
                sparse_lines = {
                    line.strip()
                    for line in str(with_cfg.get("sparse-checkout", "")).splitlines()
                    if line.strip()
                }
                assert sparse_lines == _EXPECTED_SPARSE_PATHS, (
                    f"deploy sparse-checkout must only fetch Wrangler lockfiles, got {sparse_lines!r}"
                )
                assert with_cfg.get("sparse-checkout-cone-mode") is False
    assert checkout_count >= 2, "expected checkout steps in both build and deploy"


def test_python_install_requires_hashes_and_runs_only_in_build() -> None:
    """Every pip install command must use --require-hashes against requirements-lock.txt."""
    jobs = _workflow()["jobs"]

    pip_segments = [
        seg for seg in _shell_segments(jobs["build"])
        if re.search(r"\bpip\s+install\b", seg)
    ]
    assert pip_segments, "build job must install hash-locked Python dependencies"
    for seg in pip_segments:
        assert "--require-hashes" in seg, f"unhashed pip install in build: {seg!r}"
        assert "requirements-lock.txt" in seg, f"pip install must use requirements-lock.txt: {seg!r}"
        assert not re.search(r"(?:^|\s)(?:-e(?:\s|$|\.)|--editable(?:\s|=|$))", seg), (
            f"editable pip install not allowed: {seg!r}"
        )

    deploy_runs = "\n".join(_run_commands(jobs["deploy"]))
    assert not re.search(r"\bpip\b", deploy_runs), "deploy job must not invoke pip"


def _deploy_step_index(deploy: dict) -> int:
    indices = [
        i for i, step in enumerate(deploy["steps"])
        if "pages deploy" in str(step.get("run", ""))
    ]
    assert len(indices) == 1, "expected a single Wrangler Pages deploy step"
    return indices[0]


def test_deploy_uses_lockfile_verified_wrangler_and_no_unverified_download() -> None:
    """Deploy must install Wrangler via npm ci --ignore-scripts before running pages deploy."""
    parsed = _workflow()
    serialized = yaml.safe_dump(parsed)
    assert "cloudflare/wrangler-action" not in serialized, (
        "must not use cloudflare/wrangler-action which downloads unverified wrangler versions"
    )
    assert "wranglerVersion" not in serialized, (
        "must not download a separate wranglerVersion in deploy"
    )

    deploy = parsed["jobs"]["deploy"]
    deploy_segments = _shell_segments(deploy)
    assert any(
        re.search(r"\bnpm\s+ci\b.*--prefix\s+tools/wiki\b.*--ignore-scripts\b", seg)
        for seg in deploy_segments
    ), f"deploy must run `npm ci --prefix tools/wiki ... --ignore-scripts`, got:\n{deploy_segments}"
    assert not any(
        re.search(r"\b(?:npx|npm\s+i(?:nstall)?)\b", seg)
        for seg in deploy_segments
    ), "deploy must not invoke npx or unpinned npm install"

    steps = deploy["steps"]
    npm_ci_idx = next(i for i, s in enumerate(steps) if "npm ci" in str(s.get("run", "")))
    deploy_idx = _deploy_step_index(deploy)
    assert npm_ci_idx < deploy_idx, "npm ci must run before the Wrangler Pages deploy step"

    deploy_step = steps[deploy_idx]
    assert deploy_step.get("working-directory") == "wiki"
    assert "../tools/wiki/node_modules/.bin/wrangler pages deploy" in deploy_step["run"]


def test_deploy_scopes_production_secrets_exclusively_to_deploy_step() -> None:
    """Production Cloudflare secrets must be passed only to the final Wrangler deploy step."""
    deploy = _workflow()["jobs"]["deploy"]
    assert not _has_secret_ref(deploy.get("env") or {}), (
        "deploy job-level env must not expose secrets to npm ci or artifact download"
    )

    steps = deploy["steps"]
    deploy_step = steps[_deploy_step_index(deploy)]
    for step in steps:
        if step is deploy_step:
            env = step.get("env") or {}
            assert env.get("CLOUDFLARE_API_TOKEN") == "${{ secrets.CLOUDFLARE_API_TOKEN }}"
            assert env.get("CLOUDFLARE_ACCOUNT_ID") == "${{ secrets.CLOUDFLARE_ACCOUNT_ID }}"
        else:
            assert not _has_secret_ref(step), (
                f"step {step.get('name')!r} must not receive production secrets"
            )


def test_wiki_wrangler_lockfile_carries_sha512_integrity_for_all_packages() -> None:
    """tools/wiki/package-lock.json must match package.json and hash-verify every dependency."""
    pkg = json.loads(_WIKI_PACKAGE_JSON.read_text(encoding="utf-8"))
    lock = json.loads(_WIKI_PACKAGE_LOCK.read_text(encoding="utf-8"))
    pkg_version = pkg["devDependencies"]["wrangler"]
    lock_entry = lock["packages"]["node_modules/wrangler"]
    assert lock_entry["version"] == pkg_version
    missing_integrity = [
        name
        for name, entry in lock["packages"].items()
        if name and not str(entry.get("integrity", "")).startswith("sha512-")
    ]
    assert not missing_integrity, f"lockfile entries missing sha512 integrity: {missing_integrity}"


def test_every_action_is_pinned_to_a_full_commit_sha() -> None:
    """Every GitHub Action in wiki-deploy.yml must be pinned to a 40-hex commit SHA."""
    parsed = _workflow()
    seen = 0
    for job_name, job in parsed["jobs"].items():
        for step in job["steps"]:
            uses = str(step.get("uses", ""))
            if not uses:
                continue
            seen += 1
            assert "@" in uses, f"{job_name}: {uses!r} is missing an immutable ref"
            ref = uses.split("@", 1)[1]
            assert _SHA40_RE.match(ref), (
                f"{job_name}: {uses!r} is not pinned to a full 40-char commit SHA"
            )
    assert seen >= 7, f"expected all workflow actions to be checked, saw {seen}"


def test_workflow_and_deploy_permissions_are_minimal() -> None:
    """Workflow and deploy job must stay least-privilege (no write token scopes)."""
    parsed = _workflow()
    assert parsed.get("permissions") == {"contents": "read"}
    assert parsed["jobs"]["deploy"].get("permissions") == {"contents": "read"}
