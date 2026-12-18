"""Independent production backup runner for the trusted Windows PC."""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, build_opener

from app.auth import NoRedirect
from scripts import cloud_backup as backup

ORIGIN = f"https://{backup.PRODUCTION_PROJECT}.supabase.co"
PUBLISHABLE = "sb_publishable_0TqN3Vr0_POC19zVVfmR6A_tqG2qt4M"


def request(url, headers, body=None):
    with build_opener(NoRedirect()).open(Request(url, headers=headers, data=body), timeout=30) as response:
        return json.load(response)


def run(root, credentials, secondary=None):
    archive = root / "backups/joshs-corner-production-cloud"
    tools = root / "backups/cloud-stage6-tools/pgsql/bin"
    dump, restore = (str(tools / (name + ".exe")) for name in ("pg_dump", "pg_restore"))
    owner = json.loads((root / "backups/stage7/production-owner.json").read_text("utf-8"))
    if owner["project_ref"] != backup.PRODUCTION_PROJECT:
        raise ValueError("Unexpected owner mapping")
    release = ({"project": "prj_ECR2meh8I2qeIcO6efge7vNQYB5G", "git_commit": credentials["JC_MANUAL_VERIFIED_SHA"]}
               if "JC_MANUAL_VERIFIED_SHA" in credentials else
               request("https://joshs-corner.vercel.app/release.json", {}))
    if release["project"] != "prj_ECR2meh8I2qeIcO6efge7vNQYB5G":
        raise ValueError("Unexpected production deployment")
    sha = release["git_commit"]
    session = request(ORIGIN + "/auth/v1/token?grant_type=password",
                      {"apikey": PUBLISHABLE, "Content-Type": "application/json"},
                      json.dumps({"email": credentials["JC_PRODUCTION_OWNER_EMAIL"],
                                  "password": credentials["JC_PRODUCTION_OWNER_PASSWORD"]}).encode())
    if session["user"]["id"] != owner["owner_uuid"]:
        raise ValueError("Unexpected backup identity")
    try:
        with backup.archive_lock(archive):
            package = backup.capture(archive / "rolling", credentials["JC_PRODUCTION_ADMIN_DATABASE_URL"],
                                     sha, {owner["owner_uuid"]: session["access_token"]},
                                     PUBLISHABLE, dump, restore, production=True, readiness=False)
            backup.retain(package, archive, restore, secondary, environment="production")
            m = backup.validate(package, restore)
            return {
                "last_success_utc": m["created_at"],
                "rolling_count": len(backup.validated_packages(archive / "rolling", restore, "production")),
                "monthly_count": len(backup.validated_packages(archive / "monthly", restore, "production")),
                "package_bytes": sum(p.stat().st_size for p in package.rglob("*") if p.is_file()),
            }
    finally:
        try:
            with build_opener(NoRedirect()).open(Request(ORIGIN + "/auth/v1/logout?scope=local",
                headers={"apikey": PUBLISHABLE, "Authorization": "Bearer " + session["access_token"]},
                data=b"", method="POST"), timeout=15):
                pass
        except Exception:
            pass


def health_status(root, now=None):
    path = root / "backups/joshs-corner-production-cloud/health.json"
    if not path.is_file():
        return {"status": "overdue"}
    report = json.loads(path.read_text("utf-8"))
    if report.get("last_success_utc"):
        age = (now or datetime.now(timezone.utc)) - datetime.fromisoformat(report["last_success_utc"])
        report["age_hours"] = round(age.total_seconds() / 3600, 1)
        if report["status"] == "healthy" and age.total_seconds() > 4 * 86400:
            report["status"] = "overdue"
    return report


def main():
    root = Path(os.environ["JC_BACKUP_PC_ROOT"]).resolve(strict=True)
    if sys.argv[1:] == ["status"]:
        print(json.dumps(health_status(root), indent=2))
        return 0
    health = root / "backups/joshs-corner-production-cloud/health.json"
    health.parent.mkdir(parents=True, exist_ok=True)
    previous = {}
    try:
        if health.is_file():
            previous = json.loads(health.read_text("utf-8"))
        credentials = json.load(sys.stdin)
        personal = os.getenv("OneDriveConsumer")
        secondary = Path(personal) / "Josh's Corner Cloud Backups/monthly" if personal else None
        if secondary is not None and not secondary.is_dir():
            secondary = None
        result = run(root, credentials, secondary)
        result.update(status="healthy", secondary_monthly=secondary is not None)
        print("Production backup validated and retained.")
        code = 0
    except Exception as error:
        result = dict(previous, status="failed", error_type=type(error).__name__)
        print("Production backup failed:", type(error).__name__)
        code = 1
    result["last_attempt_utc"] = datetime.now(timezone.utc).isoformat()
    temporary = health.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    temporary.replace(health)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
