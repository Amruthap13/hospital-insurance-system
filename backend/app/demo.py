"""Capstone demonstration data, created through the documented API (synthetic data only).

    ADMIN_EMAIL=... ADMIN_PASSWORD=... DEMO_PASSWORD=... \
        python -m app.demo --base-url http://127.0.0.1:8080 --documents-dir demo-documents --confirm-synthetic

Creates, in a deployment that already has an administrator (python -m app.manage create-admin):

* a department, two doctors and five patients, all activated with DEMO_PASSWORD;
* a simulated insurance provider, scheme, package and policy version with document
  requirements, a simulated insurer using the default decision rules, and the policy
  ingested into the knowledge base;
* patients staged at different points of the workflow (see docs/capstone-demo.md);
* sample documents written to --documents-dir for uploading live during the demonstration.

Every person, number and document is invented; e-mail addresses use the reserved
``.example`` domain. Never run this against a production deployment.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from app.evaluation import synthetic_documents as docs
from app.services.simulated_insurer import DEFAULT_RULES

DOMAIN = "carebridge-demo.example"
NOTES = {
    "FINAL_DIAGNOSIS": "Community-acquired pneumonia, resolved",
    "TREATMENT_SUMMARY": "IV antibiotics for three days, then oral therapy; oxygen weaned on day two",
    "DISCHARGE_RECOMMENDATION": "Primary care review in one week; repeat chest X-ray in six weeks",
    "DISCHARGE_INSTRUCTIONS": "Finish the oral antibiotics, rest, drink plenty of fluids and return if breathless.",
    "DISCHARGE_SUMMARY": "Admitted with right lower lobe pneumonia, treated and discharged in a stable condition.",
}


class Api:
    def __init__(self, base_url: str) -> None:
        self.http = httpx.Client(base_url=base_url.rstrip("/"), timeout=300)

    def call(self, method: str, path: str, token: str | None = None, **kwargs: Any) -> Any:
        response = self.http.request(method, f"/api/v1{path}", headers={"Authorization": f"Bearer {token}"} if token else {}, **kwargs)
        if response.status_code >= 400:
            raise SystemExit(f"{method} {path} failed with {response.status_code}: {response.text[:400]}")
        return response.json() if response.content else None

    def login(self, email: str, password: str) -> str:
        return self.call("POST", "/auth/login", json={"email": email, "password": password})["access_token"]


def _account(api: Api, created: dict[str, Any], password: str) -> None:
    api.call("POST", "/auth/activate", json={"token": created["activation_token"], "password": password})


def seed(api: Api, admin: str, password: str, documents_dir: Path) -> dict[str, Any]:
    if any(item["email"].endswith(DOMAIN) for item in api.call("GET", "/admin/doctors", admin)):
        raise SystemExit("Demo data already exists in this deployment; nothing was changed.")
    department = api.call("POST", "/admin/departments", admin, json={"name": "General Medicine (demo)", "description": "Synthetic demo department"})
    doctors = {}
    for key, first, last, specialty in (("primary", "Meera", "Iyer", "Internal medicine"), ("secondary", "Tomas", "Berg", "Pulmonology")):
        doctor = api.call("POST", "/admin/doctors", admin, json={"email": f"dr.{last.lower()}@{DOMAIN}", "first_name": first, "last_name": last,
                                                                 "license_number": f"DEMO-LIC-{last.upper()}", "specialty": specialty, "department_id": department["id"]})
        _account(api, doctor, password)
        doctors[key] = {**doctor, "token": api.login(doctor["email"], password)}

    provider = api.call("POST", "/insurance/providers", admin, json={"name": "Synthetic Mutual Health (demo)", "code": "DEMO-SMH", "contact_email": f"claims@{DOMAIN}"})
    scheme = api.call("POST", "/insurance/schemes", admin, json={"provider_id": provider["id"], "name": "Family Health Scheme (demo)", "code": "DEMO-FHS",
                                                                 "description": "SIMULATED scheme for demonstrations", "eligibility_conditions": {"min_age": 18}})
    package = api.call("POST", "/insurance/packages", admin, json={
        "scheme_id": scheme["id"], "name": "Inpatient Gold (demo)", "code": "DEMO-GOLD", "coverage_limit": 100000, "waiting_period_days": 0,
        "benefits": ["Inpatient room and board", "Intensive care unit (ICU) care", "Diagnostic imaging during admission"],
        "exclusions": ["Cosmetic surgery", "Experimental treatment without insurer review"], "applicable_conditions": {"required_fields": ["requested_amount"]}, "is_simulated": True})
    policy = api.call("POST", "/insurance/policies", admin, json={
        "package_id": package["id"], "effective_from": "2026-01-01", "policy_details": {"label": "SIMULATED DEMO POLICY", "co_payment": "10% patient co-payment"},
        "rules": [{"code": "ADULT", "description": "Members must be adults", "rule_type": "MIN_AGE", "rule_value": {"value": 18}}],
        "document_requirements": [{"document_type": "IDENTITY_PROOF", "description": "Government identity document"},
                                  {"document_type": "HOSPITAL_BILL", "description": "Itemised hospital bill"},
                                  {"document_type": "DIAGNOSTIC_REPORT", "description": "Supporting test results", "required": False}]})
    api.call("POST", "/insurer/insurers", admin, json={"provider_id": provider["id"], "code": "DEMO-SIM", "name": "Synthetic Mutual Health decision engine (simulated)",
                                                       "rules": DEFAULT_RULES.model_dump(mode="json")})
    chunks = api.call("POST", "/knowledge/ingest", admin, json={"policy_version_id": policy["id"]})["chunks_created"]
    requirement = {item["document_type"]: item["id"] for item in policy["document_requirements"]}

    def patient(first: str, last: str, mrn: str, reason: str, amount: int) -> dict[str, Any]:
        email = f"{first.lower()}.{last.lower()}@{DOMAIN}"
        created = api.call("POST", "/patients", admin, json={"email": email, "first_name": first, "last_name": last,
                                                             "date_of_birth": "1984-05-17", "medical_record_number": mrn, "phone": "+1-555-0142", "address": "1 Synthetic Lane"})
        _account(api, created, password)
        api.call("POST", "/admin/assignments", admin, json={"doctor_id": doctors["primary"]["id"], "patient_id": created["id"]})
        admission = api.call("POST", "/admin/admissions", admin, json={"patient_id": created["id"], "admitting_doctor_id": doctors["primary"]["id"], "reason": reason})
        application = api.call("POST", "/insurance/applications", admin, json={"patient_id": created["id"], "admission_id": admission["id"], "package_id": package["id"],
                                                                               "policy_version_id": policy["id"], "requested_amount": amount})
        return {"id": created["id"], "email": email, "name": f"{first} {last}", "admission_id": admission["id"], "application_id": application["id"],
                "token": api.login(email, password)}

    def upload(person: dict[str, Any], document: docs.SyntheticDocument, *, scanned: bool = False) -> str:
        content, mime, suffix = (docs.png_bytes(document), "image/png", "png") if scanned else (docs.pdf_bytes(document), "application/pdf", "pdf")
        uploaded = api.call("POST", f"/documents/patient/applications/{person['application_id']}", person["token"], files={"file": (f"{document.key}.{suffix}", content, mime)},
                            data={"document_type": document.document_type, "requirement_id": requirement[document.document_type]})
        deadline = time.time() + 180
        while time.time() < deadline and api.call("GET", f"/documents/{uploaded['id']}", person["token"])["status"] not in {"PROCESSED", "PROCESSING_FAILED"}:
            time.sleep(2)
        return uploaded["id"]

    def documents_verified(person: dict[str, Any], amount: int) -> None:
        for document in (docs.identity_proof(person["name"]), docs.hospital_bill(person["name"], amount)):
            api.call("PATCH", f"/documents/{upload(person, document, scanned=document.document_type == 'IDENTITY_PROOF')}/review", admin,
                     json={"status": "VERIFIED", "reason": "Matches the patient record"})
        for status_value in ("SUBMITTED", "UNDER_REVIEW"):
            api.call("PATCH", f"/insurance/applications/{person['application_id']}/status", admin, json={"status": status_value})
        api.call("POST", f"/insurance/applications/{person['application_id']}/eligibility", admin)
        api.call("POST", f"/agents/workflow/applications/{person['application_id']}", admin)

    def clinically_ready(person: dict[str, Any]) -> None:
        doctor = doctors["primary"]["token"]
        treatment = api.call("POST", f"/doctor/patients/{person['id']}/treatments", doctor, json={
            "diagnosis": "Right lower lobe pneumonia", "treatment_plan": "IV antibiotics, then oral therapy", "admission_id": person["admission_id"]})
        api.call("PATCH", f"/doctor/treatments/{treatment['id']}/status", doctor, json={"status": "TREATMENT_ONGOING", "notes": "Antibiotics started"})
        for note_type, content in NOTES.items():
            api.call("POST", f"/discharge/doctor/admissions/{person['admission_id']}/notes", doctor, json={"note_type": note_type, "content": content})
        api.call("POST", f"/discharge/doctor/admissions/{person['admission_id']}/ready", doctor, json={"notes": "Afebrile for 48 hours"})

    # Stage 1: new application, nothing uploaded - upload the sample documents live.
    priya = patient("Priya", "Sharma", "DEMO-MRN-1001", "Community-acquired pneumonia", 6000)
    # Stage 2: documents processed and waiting for verification.
    arjun = patient("Arjun", "Mehta", "DEMO-MRN-1002", "Community-acquired pneumonia", 4000)
    upload(arjun, docs.identity_proof(arjun["name"]), scanned=True)
    upload(arjun, docs.hospital_bill(arjun["name"], 4000))
    # Stage 3: approved by the simulated insurer and clinically ready - complete the discharge live.
    lena = patient("Lena", "Fischer", "DEMO-MRN-1003", "Community-acquired pneumonia", 5000)
    documents_verified(lena, 5000)
    api.call("POST", f"/insurer/applications/{lena['application_id']}/submissions", admin)
    clinically_ready(lena)
    # Stage 4: rejected (excluded admission reason) - shows self-pay discharge.
    omar = patient("Omar", "Haddad", "DEMO-MRN-1004", "Cosmetic surgery revision", 3000)
    documents_verified(omar, 3000)
    api.call("POST", f"/insurer/applications/{omar['application_id']}/submissions", admin)
    clinically_ready(omar)
    # Stage 5: manual review pending - shows the authorized discharge exception.
    sofia = patient("Sofia", "Rossi", "DEMO-MRN-1005", "Experimental therapy for refractory pneumonia", 4500)
    documents_verified(sofia, 4500)
    api.call("POST", f"/insurer/applications/{sofia['application_id']}/submissions", admin)
    clinically_ready(sofia)

    documents_dir.mkdir(parents=True, exist_ok=True)
    samples = {"identity_proof_scan.png": docs.png_bytes(docs.identity_proof(priya["name"])), "hospital_bill.pdf": docs.pdf_bytes(docs.hospital_bill(priya["name"], 6000)),
               "hospital_bill_unreadable.pdf": docs.pdf_bytes(docs.unreadable_bill(priya["name"])), "diagnostic_report.pdf": docs.pdf_bytes(docs.diagnostic_report(priya["name"]))}
    for name, content in samples.items():
        (documents_dir / name).write_bytes(content)
    return {"doctors": [doctors[key]["email"] for key in doctors], "knowledge_chunks": chunks, "sample_documents": sorted(samples),
            "patients": {stage: person["email"] for stage, person in (("1-new-application", priya), ("2-awaiting-verification", arjun), ("3-approved-ready", lena),
                                                                     ("4-rejected-ready", omar), ("5-manual-review-ready", sofia))}}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.demo")
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--documents-dir", default="demo-documents")
    parser.add_argument("--confirm-synthetic", action="store_true", help="confirm this is a demonstration or test deployment")
    args = parser.parse_args(argv)
    if not args.confirm_synthetic:
        raise SystemExit("Refusing to run without --confirm-synthetic: this creates demonstration accounts and records.")
    password = os.environ.get("DEMO_PASSWORD", "")
    if len(password) < 12:
        raise SystemExit("Set DEMO_PASSWORD (at least 12 characters): every demo account uses it.")
    api = Api(args.base_url)
    summary = seed(api, api.login(os.environ["ADMIN_EMAIL"], os.environ["ADMIN_PASSWORD"]), password, Path(args.documents_dir))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
