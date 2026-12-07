"""Phase 10 frontend review in headless Edge against the production build (nginx) of the test deployment."""
import json, re, sys
from pathlib import Path
from playwright.sync_api import expect, sync_playwright

SP = Path(sys.argv[1]); BASE = sys.argv[2]; creds = json.loads((SP / "p10_demo_creds.json").read_text())
SHOTS = SP / "ui_p10"; SHOTS.mkdir(exist_ok=True)
results, console_errors, server_errors, a11y, overflow = [], [], [], [], []

A11Y_JS = """() => {
  const issues = [];
  const named = el => (el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || el.getAttribute('title') || '').trim();
  for (const el of document.querySelectorAll('input:not([type=hidden]), select, textarea')) {
    const labelled = el.closest('label') || (el.id && document.querySelector(`label[for="${el.id}"]`)) || named(el);
    if (!labelled) issues.push(`unlabelled ${el.tagName.toLowerCase()} name=${el.name || '?'}`);
  }
  for (const el of document.querySelectorAll('button, a[href]')) {
    if (!(el.innerText || '').trim() && !named(el)) issues.push(`unnamed ${el.tagName.toLowerCase()} ${el.className}`);
  }
  for (const el of document.querySelectorAll('img')) if (!el.hasAttribute('alt')) issues.push('img without alt');
  if (!document.querySelector('h1')) issues.push('no h1');
  return issues;
}"""


def check(name, fn):
    try:
        fn(); results.append(("PASS", name))
    except Exception as exc:
        results.append(("FAIL", f"{name}: {' | '.join(str(exc).splitlines()[:5])[:600]}"))


def context(browser, label, mobile=False):
    c = browser.new_context(viewport={"width": 390, "height": 844} if mobile else {"width": 1440, "height": 900}, ignore_https_errors=True)
    p = c.new_page()
    p.on("console", lambda m: console_errors.append(f"{label}: {m.text}") if m.type == "error" else None)
    p.on("response", lambda r: server_errors.append(f"{label}: {r.status} {r.url}") if r.status >= 500 else None)
    return c, p


def login(p, email, password):
    p.goto(f"{BASE}/login"); p.fill('input[type="email"]', email); p.fill('input[type="password"]', password)
    p.get_by_role("button", name=re.compile("Sign in")).click(); p.wait_for_url(lambda u: "/login" not in u, timeout=15000)


def tour(browser, role, email, mobile=False):
    label = f"{role}{'-mobile' if mobile else ''}"
    c, p = context(browser, label, mobile)
    try:
        login(p, email, creds["password"])
        links = p.eval_on_selector_all(".side-nav a", "els => els.map(e => [e.getAttribute('href'), e.innerText.trim()])")
        assert links, "no navigation links"
        for href, text in links:
            p.goto(f"{BASE}{href}"); p.wait_for_load_state("networkidle")
            expect(p.locator("h1").first).to_be_visible()
            assert p.get_by_text("is ready for live data").count() == 0, f"placeholder page at {href}"
            for issue in p.evaluate(A11Y_JS):
                a11y.append(f"{label} {href}: {issue}")
            if mobile and p.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"):
                overflow.append(f"{label} {href}: {p.evaluate('document.documentElement.scrollWidth')}px wide")
            if not mobile:
                p.screenshot(path=str(SHOTS / f"{role.lower()}_{href.strip('/').replace('/', '_') or 'home'}.png"), full_page=True)
        if mobile:
            p.goto(f"{BASE}/{role.lower()}"); p.get_by_role("button", name="Open navigation").click()
            expect(p.locator(".sidebar.sidebar-open")).to_be_visible()
            p.locator(".side-nav a").nth(1).click(); expect(p.locator(".sidebar.sidebar-open")).to_have_count(0)
            p.screenshot(path=str(SHOTS / f"{role.lower()}_mobile.png"), full_page=True)
        results.append(("INFO", f"{label}: {len(links)} pages visited"))
    finally:
        c.close()


def activation_flow(browser):
    c, p = context(browser, "activation-admin")
    try:
        login(p, creds["admin_email"], creds["admin_password"])
        p.goto(f"{BASE}/admin/patients"); p.get_by_role("button", name="+ Register patient").click()
        form = p.get_by_role("form", name="Register patient")
        form.locator('input[name="first_name"]').fill("Nadia"); form.locator('input[name="last_name"]').fill("Walkthrough")
        form.locator('input[name="email"]').fill(creds["new_patient_email"]); form.locator('input[name="date_of_birth"]').fill("1991-09-09")
        form.locator('input[name="medical_record_number"]').fill(creds["new_patient_mrn"])
        form.get_by_role("button", name="Create patient account").click()
        link = p.get_by_label("Activation link for Nadia Walkthrough")
        expect(link).to_be_visible()
        url = link.input_value(); assert "/activate#token=" in url, url
        p.screenshot(path=str(SHOTS / "admin_activation_link.png"), full_page=True)
    finally:
        c.close()
    c, p = context(browser, "activation-patient")
    try:
        p.goto(url.replace("http://127.0.0.1:8088", BASE))
        p.get_by_label("New password").fill("short"); p.get_by_label("Repeat the password").fill("short")
        p.get_by_role("button", name="Activate account").click(); expect(p.get_by_role("alert")).to_contain_text("at least 8")
        p.get_by_label("New password").fill("Walkthrough-pass-1"); p.get_by_label("Repeat the password").fill("Walkthrough-pass-1")
        p.get_by_role("button", name="Activate account").click(); expect(p.get_by_text("Your account is active.")).to_be_visible()
        assert "token" not in p.url, "token left in the address bar"
        p.screenshot(path=str(SHOTS / "patient_activation_done.png"), full_page=True)
        p.get_by_role("link", name="Continue to sign in").click()
        login(p, creds["new_patient_email"], "Walkthrough-pass-1"); expect(p).to_have_url(re.compile(r"/patient$"))
        p.goto(f"{BASE}/activate#token=" + url.split("token=")[1])  # one-time: reuse is refused
        p.get_by_label("New password").fill("Another-pass-22"); p.get_by_label("Repeat the password").fill("Another-pass-22")
        p.get_by_role("button", name="Activate account").click(); expect(p.get_by_role("alert")).to_contain_text("invalid or expired")
    finally:
        c.close()


def error_states(browser):
    c, p = context(browser, "errors")
    try:
        p.goto(f"{BASE}/admin/discharges"); expect(p).to_have_url(re.compile(r"/login$"))  # unauthenticated -> sign in
        p.fill('input[type="email"]', "nobody@carebridge-demo.example"); p.fill('input[type="password"]', "wrong-password-1")
        p.get_by_role("button", name=re.compile("Sign in")).click(); expect(p.get_by_role("alert")).to_contain_text("Invalid email or password")
        login(p, creds["patients"]["1-new-application"], creds["password"])
        p.goto(f"{BASE}/admin/patients"); expect(p).to_have_url(re.compile(r"/patient$"))  # wrong role -> own portal
    finally:
        c.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="msedge", headless=True)
    check("activation: admin registers a patient, link shown once, patient activates and signs in, link is one-time", lambda: activation_flow(browser))
    check("error states: unauthenticated redirect, failed sign-in message, wrong-role redirect", lambda: error_states(browser))
    for role, email in (("ADMIN", creds["admin_email"]), ("DOCTOR", creds["doctor"]), ("PATIENT", creds["patients"]["3-approved-ready"])):
        if role == "ADMIN":
            creds_password = creds["password"]; creds["password"] = creds["admin_password"]
        check(f"{role} portal: every page renders (desktop)", lambda: tour(browser, role, email))
        check(f"{role} portal: every page renders without horizontal overflow, menu works (mobile)", lambda: tour(browser, role, email, mobile=True))
        if role == "ADMIN":
            creds["password"] = creds_password
    browser.close()

for status, name in results:
    print(status, "-", name)
unexpected = [e for e in console_errors if not re.search(r"status of (400|401|403|404|409|422)", e)]
print("console errors:", len(console_errors), "| unexpected:", unexpected or "none")
print("server errors (5xx):", server_errors or "none")
print("accessibility issues:", len(a11y)); [print("  ", item) for item in sorted(set(a11y))[:40]]
print("mobile overflow:", overflow or "none")
