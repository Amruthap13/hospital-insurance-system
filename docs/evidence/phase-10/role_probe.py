"""Live role and isolation probe against the deployed test stack, using the synthetic demo accounts."""
import json, subprocess, sys
from pathlib import Path
import httpx

SP = Path(sys.argv[1]); BASE = sys.argv[2]; creds = json.loads((SP / "p10_demo_creds.json").read_text())
c = httpx.Client(base_url=f"{BASE}/api/v1", timeout=60)
results = []

def token(email, password=None):
    r = c.post("/auth/login", json={"email": email, "password": password or creds["password"]}); r.raise_for_status(); return r.json()["access_token"]

def check(name, method, path, tok, expected, **kw):
    r = c.request(method, path, headers={"Authorization": f"Bearer {tok}"} if tok else {}, **kw)
    ok = r.status_code in expected; results.append((ok, name, r.status_code)); return r

admin = token(creds["admin_email"], creds["admin_password"])
iyer, berg = token("dr.iyer@carebridge-demo.example"), token("dr.berg@carebridge-demo.example")
priya, lena = token(creds["patients"]["1-new-application"]), token(creds["patients"]["3-approved-ready"])
patients = {p["medical_record_number"]: p for p in c.get("/admin/patients", headers={"Authorization": f"Bearer {admin}"}).json()}
priya_id, lena_id = patients["DEMO-MRN-1001"]["id"], patients["DEMO-MRN-1003"]["id"]
lena_docs = c.get("/documents/mine", headers={"Authorization": f"Bearer {lena}"})
lena_doc = lena_docs.json()[0]["id"] if lena_docs.status_code == 200 and lena_docs.json() else None

# Admin
check("admin lists patients", "GET", "/admin/patients", admin, {200})
check("admin cannot write clinical notes (doctor-only)", "POST", f"/doctor/patients/{priya_id}/treatments", admin, {403}, json={"diagnosis": "x", "treatment_plan": "y"})
# Doctor
check("assigned doctor reads patient", "GET", f"/patients/{priya_id}", iyer, {200})
check("unassigned doctor cannot read patient", "GET", f"/patients/{priya_id}", berg, {403, 404})
check("unassigned doctor cannot add treatment", "POST", f"/doctor/patients/{priya_id}/treatments", berg, {403, 404}, json={"diagnosis": "x", "treatment_plan": "y"})
check("doctor cannot list all patients (admin)", "GET", "/admin/patients", iyer, {403})
check("doctor cannot configure insurer", "GET", "/insurer/insurers", iyer, {403})
check("doctor cannot run workflow agent", "POST", "/agents/workflow/applications/00000000-0000-0000-0000-000000000000", iyer, {403})
# Patient
check("patient reads own profile", "GET", "/patients/me", priya, {200})
check("patient cannot read another patient's profile", "GET", f"/patients/{lena_id}", priya, {403, 404})
if lena_doc:
    check("patient cannot read another patient's document", "GET", f"/documents/{lena_doc}", priya, {403, 404})
    check("patient cannot download another patient's document", "GET", f"/documents/{lena_doc}/download", priya, {403, 404})
    check("doctor cannot review documents (admin)", "PATCH", f"/documents/{lena_doc}/review", iyer, {403}, json={"status": "VERIFIED", "reason": "x"})
check("patient cannot submit to insurer", "POST", "/insurer/applications/00000000-0000-0000-0000-000000000000/submissions", priya, {403})
check("patient cannot use admin discharge", "GET", "/discharge/admin/queue", priya, {403, 404})
# Session expiry, enforced server-side on PostgreSQL
probe = token(creds["patients"]["2-awaiting-verification"])
import jwt; jti = jwt.decode(probe, options={"verify_signature": False})["jti"]
check("fresh session works", "GET", "/auth/me", probe, {200})
sql = f"update auth_sessions set expires_at = now() - interval '1 second' where token_jti = '{jti}'"
subprocess.run(["docker", "exec", "carebridge-p10test-db-1", "sh", "-c", f'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -qc "{sql}"'], check=True)
check("expired session refused", "GET", "/auth/me", probe, {401})

for ok, name, code in results: print("PASS" if ok else "FAIL", code, name)
print(f"{sum(ok for ok, *_ in results)}/{len(results)} passed")
