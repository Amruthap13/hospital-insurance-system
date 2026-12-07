"""Create explicitly simulated insurance configuration for local development only."""

from sqlalchemy import select

from app.core.config import get_settings
from app.db.models import InsurancePackage, InsuranceProvider, InsuranceScheme, PolicyVersion, SimulatedInsurer
from app.db.session import SessionLocal
from app.services.simulated_insurer import DEFAULT_RULES


def seed_simulated_insurance() -> None:
    settings = get_settings()
    if settings.app_env not in {"development", "test"}:
        raise RuntimeError("Simulated insurance fixtures are only permitted in development or test environments")
    with SessionLocal() as db:
        provider = db.scalar(select(InsuranceProvider).where(InsuranceProvider.code == "SIM-DEV-INSURER"))
        if provider is None:
            provider = InsuranceProvider(name="Simulated Development Insurer", code="SIM-DEV-INSURER", contact_email="simulated@example.invalid")
            db.add(provider); db.flush()
        scheme = db.scalar(select(InsuranceScheme).where(InsuranceScheme.code == "SIM-DEV-SCHEME"))
        if scheme is None:
            scheme = InsuranceScheme(provider_id=provider.id, name="Simulated Development Scheme", code="SIM-DEV-SCHEME", description="SIMULATED DEVELOPMENT DATA ONLY", eligibility_conditions={"min_age": 18})
            db.add(scheme); db.flush()
        package = db.scalar(select(InsurancePackage).where(InsurancePackage.code == "SIM-DEV-PACKAGE"))
        if package is None:
            package = InsurancePackage(scheme_id=scheme.id, name="Simulated Development Package", code="SIM-DEV-PACKAGE", coverage_limit=100000, waiting_period_days=0, benefits=["SIMULATED inpatient coverage"], exclusions=["SIMULATED elective exclusions"], applicable_conditions={"required_fields": ["requested_amount"]}, is_simulated=True)
            db.add(package); db.flush()
        if db.scalar(select(PolicyVersion).where(PolicyVersion.package_id == package.id)) is None:
            db.add(PolicyVersion(package_id=package.id, version_number=1, effective_from=__import__("datetime").date.today(), policy_details={"label": "SIMULATED DEVELOPMENT POLICY", "source": "SIMULATED_DEVELOPMENT_FIXTURE"}))
        if db.scalar(select(SimulatedInsurer).where(SimulatedInsurer.provider_id == provider.id)) is None:
            db.add(SimulatedInsurer(provider_id=provider.id, code="SIMINS", name="Simulated Development Insurer (rules engine)",
                                    rules=DEFAULT_RULES.model_dump(mode="json"), rules_version=1, is_active=True))
        db.commit()


if __name__ == "__main__":
    seed_simulated_insurance()
    print("Created or preserved clearly labelled simulated insurance fixtures.")
