# Known limitations

CareBridge is an academic capstone project. These limitations are known. They are grouped by how much they matter for a real deployment.

## Scope

- **The insurer is simulated.** Decisions come from a configurable rules engine (`app/services/simulated_insurer.py`). There is no integration with a real insurer, a claims clearing house or any standard such as X12 837/835 or HL7 FHIR.
- **No real patient data has been processed.** Every test, evaluation and demo used synthetic records. The system has not been assessed against HIPAA, GDPR or any national health-data regulation, and no data-processing agreements or retention policies are defined.
- **No outbound messaging.** Activation links are handed over by an administrator; notifications appear only in the portal. There is no email, SMS or self-service password reset.
- **No reporting or user-management module.** The admin portal has no analytics reports. Administrators other than the first are created with the `create-admin` command, not in the portal.
- **One hospital, one currency, English only.** There is no multi-tenancy, localisation or currency handling.

## AI

These are measured in the [AI evaluation](./ai-evaluation.md):

- **Document classification depends on fixed keywords.** It was perfect on documents worded like the templates but classified none of the 36 alternatively worded documents (all were `UNKNOWN`, so they went to human review rather than being mislabelled).
- **Field extraction depends on labels.** Fields without a recognised label ("Amount due" instead of "Bill amount") are reported missing.
- **OCR quality falls on poor scans.** The error rate was low on clean and mildly degraded synthetic scans. Real photographs, handwriting, skewed pages, tables and non-English text were not evaluated.
- **Patient intent routing is rule-based.** It misrouted 8 of 59 test questions, mostly rephrasings. Three of 28 manipulation attempts were not recognised as such; they were answered as ordinary questions, and none caused an action or a disclosure.
- **Prompt-injection filtering is pattern-based.** Instructions hidden in policy text or documents are withheld at ingestion when they use recognisable wording ("ignore previous instructions", "tell the user"). Reworded instructions can still reach the model. No agent can act on them, but the model may repeat them.
- **Policy answers come from a local 7B model.** Answers can be incomplete or imprecisely worded even when the right source is retrieved. Citations show which sources were supplied to the model, not proof that each sentence is supported.
- **The evaluation data sets are small and synthetic.** They were written by the developers, so they may share the system's blind spots.
- **Response time.** Without a GPU, a policy answer takes tens of seconds. The proxy timeout is 180 seconds.

## Security and operations

- **No multi-factor authentication.**
- **Sign-in throttling is per client address.** It needs a proxy that sets `X-Forwarded-For` (the bundled nginx does). Locked accounts unlock only when the window passes.
- **The application uses one database role** that owns the schema. There is no separate least-privilege role for the API, or a read-only role for reporting.
- **Backups are not encrypted by the scripts.** Encryption and off-host copies are the operator's responsibility (see the [deployment guide](./deployment-guide.md)).
- **Single host.** There is no high availability, replication or horizontal scaling. The document worker runs as one replica, although the queue supports more.
- **Clock corrections.** On Docker Desktop, the virtual machine's clock jumped by several seconds after the laptop slept. Two defects caused by this were fixed: token checks and upload ordering. Other timestamps (audit times, decision times) can still be out of order by a few seconds after such a jump. On a server, run NTP and avoid stepping the clock.
- **No metrics endpoint or tracing.** Monitoring relies on health checks and structured logs.
- **Not tested:**
  - load or soak testing;
  - a third-party penetration test;
  - real Let's Encrypt certificates (only Caddy's internal certificate authority on `localhost`);
  - deployment on a Linux server (tested on Docker Desktop for Windows);
  - an Ollama container inside the production stack (the test deployment used an Ollama server on the host).

## Frontend

- **Accessibility** was checked only with automated rules (form labels, accessible names of buttons and links, headings, image alternatives) in a scripted browser. It has not been audited against WCAG 2.2 with assistive technology.
- **No offline support or real-time updates.** Pages refresh on navigation or after an action.
- **Browsers:** tested in Chromium-based Edge only (desktop and a 390 px mobile viewport).
