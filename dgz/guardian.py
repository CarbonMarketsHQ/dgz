"""S6 Guardian.

Every step of the procedure has a Guardian REST route, including the two most
often carried out through the policy editor: importing a schema workbook and
running a recorded policy test.

This stage confirms the routes are available on the target instance and, when
asked and authenticated, imports the generated workbooks into a policy's topic.
The transport and the credential store belong to `gdn`, the Guardian command
line interface, so the engine and an operator authenticate the same way.

`gdn` is an optional dependency (the `guardian` extra, also in `all`). Every other
stage runs without it. This one fails with a message naming the extra.
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional

from .contracts import Package, Stage, now_iso, write_json

EXTRA_HINT = (
    "the Guardian stage needs gdn, the Guardian CLI, installed where dgz can import it. "
    "Run `dgz setup` to install the gdn command and log in, and `dgz doctor` to check. "
    "For the library, reinstall dgz with its `all` extra: "
    "`uv tool install --force \"dgz[all] @ git+https://github.com/CarbonMarketsHQ/dgz\"` "
    "(or add `--extra all` to `uv sync` in a checkout). "
    "Or skip this stage with `--skip guardian`"
)


class GdnMissing(RuntimeError):
    """gdn is not importable in this environment."""


def _gdn():
    """(Guardian, GuardianError, load_profile), or GdnMissing naming the extra."""
    try:
        from gdn.client import Guardian
        from gdn.config import load_profile
        from gdn.errors import GuardianError
    except ImportError as exc:
        raise GdnMissing(EXTRA_HINT) from exc
    return Guardian, GuardianError, load_profile


# Routes probed to establish that the instance is answering. A 401 counts as
# available: the route exists and is enforcing authentication.
PROBE_ENDPOINTS: List[tuple] = [
    ("GET", "/policies", "policy list"),
    ("GET", "/schemas", "schema list"),
    ("GET", "/tools", "tool list"),
    ("GET", "/modules", "module list"),
    ("GET", "/artifacts", "artifact list"),
    ("GET", "/schemas/system/entity/STANDARD_REGISTRY", "system schemas"),
]

# Each step of the procedure and the route that performs it.
CAPABILITIES: List[Dict[str, str]] = [
    {"step": "Import schema workbook", "endpoint": "POST /schemas/{topicId}/import/xlsx", "ui_only": "no", "command": "gdn schema import"},
    {"step": "Preview schema workbook", "endpoint": "POST /schemas/import/xlsx/preview", "ui_only": "no", "command": "gdn schema preview"},
    {"step": "Create draft policy", "endpoint": "POST /policies", "ui_only": "no", "command": "gdn policy create"},
    {"step": "Import policy bundle", "endpoint": "POST /policies/import/file", "ui_only": "no", "command": "gdn policy import"},
    {"step": "Validate policy config", "endpoint": "POST /policies/validate", "ui_only": "no", "command": "gdn policy validate"},
    {"step": "Switch to dry run", "endpoint": "PUT /policies/{id}/dry-run", "ui_only": "no", "command": "gdn policy dry-run"},
    {"step": "Create virtual user", "endpoint": "POST /policies/{id}/dry-run/user", "ui_only": "no", "command": "gdn user create"},
    {"step": "Read produced documents", "endpoint": "GET /policies/{id}/dry-run/artifacts", "ui_only": "no", "command": "gdn policy artifacts"},
    {"step": "Submit to a workflow block", "endpoint": "POST /policies/{id}/tag/{tag}/blocks", "ui_only": "no", "command": "gdn block send"},
    {"step": "Replay a recorded test", "endpoint": "POST /policies/{id}/test/{testId}/start", "ui_only": "no", "command": "gdn test start"},
    {"step": "Read test result", "endpoint": "GET /policies/{id}/test/{testId}/details", "ui_only": "no", "command": "gdn test details"},
]

WORKBOOKS = ("project-design.xlsx", "monitoring-report.xlsx", "emission-reduction.xlsx")


def _profile(load_profile, base_url: Optional[str]):
    profile = load_profile()
    if base_url:
        profile.url = base_url.rstrip("/")
    return profile


def probe(base_url: Optional[str] = None) -> Dict[str, Any]:
    Guardian, GuardianError, load_profile = _gdn()
    profile = _profile(load_profile, base_url)
    client = Guardian(profile, timeout=25)

    results = []
    for method, path, label in PROBE_ENDPOINTS:
        try:
            client.request(method, path, auth=bool(profile.token))
            status = 200
        except GuardianError as exc:
            status = exc.status
        results.append(
            {
                "endpoint": f"{method} {path}",
                "label": label,
                "status": status,
                "reachable": status in (200, 401, 403),
            }
        )

    return {
        "generated_at": now_iso(),
        "base_url": profile.url,
        "endpoints": results,
        "capabilities": CAPABILITIES,
        "reachable": sum(1 for r in results if r["reachable"]),
        "total": len(results),
        "authenticated": bool(profile.token),
    }


def import_workbooks(client, GuardianError, pkg: Package, policy: Optional[str],
                     topic: Optional[str]) -> Dict[str, Any]:
    """Import the generated workbooks into one policy's topic.

    Schemas belong to a policy topic, not to the registry account's topic, so
    the target has to be named: `--policy <id>` (its topic is read back) or
    `--topic <id>`. Importing into the account topic puts the schemas somewhere
    no policy can use them.
    """
    out: Dict[str, Any] = {"imports": []}
    if not topic and policy:
        record = client.policy(policy) or {}
        topic = record.get("topicId")
        if not topic:
            out["auth_error"] = f"policy {policy} has no topicId"
            return out
    if not topic:
        out["auth_error"] = "--import-schemas needs --policy <policyId> or --topic <topicId>"
        return out
    out["topicId"] = topic
    for fname in WORKBOOKS:
        path = pkg.path("schemas", fname)
        if not os.path.exists(path):
            continue
        try:
            client.schema_preview_xlsx(path)
            client.schema_import_xlsx(topic, path)
            out["imports"].append({"file": fname, "preview": True, "imported": True, "error": ""})
        except GuardianError as exc:
            out["imports"].append(
                {"file": fname, "preview": False, "imported": False, "error": str(exc)[:300]}
            )
    return out


def run(pkg: Package, base_url: Optional[str] = None, do_import: bool = False,
        policy: Optional[str] = None, topic: Optional[str] = None) -> Stage:
    started = time.time()

    def failed(headline: str, **metrics: Any) -> Stage:
        write_json(pkg.report_file("guardian.json"),
                   {"generated_at": now_iso(), "package": pkg.id, "error": headline})
        return Stage(
            id="S6", name="Guardian", mode="deterministic", status="fail", headline=headline,
            metrics=metrics, artefacts=["reports/guardian.json"],
            duration_ms=int((time.time() - started) * 1000), gate="G6-GUARDIAN",
        )

    try:
        Guardian, GuardianError, load_profile = _gdn()
    except GdnMissing as exc:
        return failed(str(exc), gdn_installed=False)

    profile = _profile(load_profile, base_url)
    if not (profile.url or "").strip():
        return failed(
            "no Guardian URL: pass --guardian-url, set GUARDIAN_URL, or run `gdn login --url ...`",
            gdn_installed=True,
        )

    result: Dict[str, Any] = {"generated_at": now_iso(), "package": pkg.id}
    try:
        result["probe"] = probe(base_url)
        client = Guardian(profile)
    except GuardianError as exc:
        return failed(f"Guardian at {profile.url} is not usable: {exc}", gdn_installed=True)
    authenticated = bool(profile.token)

    imports: List[Dict[str, Any]] = []
    if do_import and authenticated:
        try:
            done = import_workbooks(client, GuardianError, pkg, policy, topic)
            imports = done.pop("imports")
            result.update(done)
        except GuardianError as exc:
            result["auth_error"] = str(exc)[:300]
    elif do_import:
        result["auth_error"] = "no stored credentials; run `gdn login` or set GUARDIAN_TOKEN"

    result["authenticated"] = authenticated
    result["imports"] = imports
    result["calls"] = client.calls[-40:]
    write_json(pkg.report_file("guardian.json"), result)

    p = result["probe"]
    status = "pass" if p["reachable"] == p["total"] else ("warn" if p["reachable"] else "fail")
    if do_import and result.get("auth_error"):
        status = "fail"
    headline = (
        f"{p['reachable']} of {p['total']} endpoints available, "
        f"{len(CAPABILITIES)} procedure steps covered by the API"
    )
    if imports:
        ok = sum(1 for i in imports if i["imported"])
        headline += f", {ok} of {len(imports)} workbooks imported"
    if result.get("auth_error"):
        headline += f"; import not done: {result['auth_error']}"

    return Stage(
        id="S6",
        name="Guardian",
        mode="deterministic",
        status=status,
        headline=headline,
        metrics={
            "endpoints_reachable": p["reachable"],
            "endpoints_probed": p["total"],
            "api_capabilities": len(CAPABILITIES),
            "ui_only_steps": sum(1 for c in CAPABILITIES if c["ui_only"] == "yes"),
            "authenticated": authenticated,
            "workbooks_imported": sum(1 for i in imports if i.get("imported")),
        },
        artefacts=["reports/guardian.json"],
        duration_ms=int((time.time() - started) * 1000),
        gate="G6-GUARDIAN",
    )
